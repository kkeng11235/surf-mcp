"""MCP tool definitions."""

import argparse
import logging
import os
import sqlite3
import sys
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import httpx
import uvicorn
import yaml
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from surf_mcp import observations, sessions
from surf_mcp.forecast_log import log_path
from surf_mcp.http import create_app
from surf_mcp.models import (
    BestSessions,
    Forecast,
    Observation,
    ObservationList,
    ObservedVerdict,
    SavedObservation,
    SpotAdvisory,
    SpotInfo,
    SpotList,
    TideTimes,
    WindClass,
    Window,
)
from surf_mcp.profiles import Profile, load_profiles
from surf_mcp.scoring import active_advisories
from surf_mcp.settings import profiles_path, spots_path
from surf_mcp.sources.open_meteo import (
    DEFAULT_MARINE_MODEL,
    DEFAULT_WEATHER_MODEL,
    MARINE,
    MAX_DAYS,
    WEATHER,
    OpenMeteo,
    UpstreamError,
    localise,
)
from surf_mcp.spots import Spot, load_spots
from surf_mcp.tides import TideError, events_on_days, tide_at

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)
ObservedAt = Annotated[
    datetime,
    Field(description="Date and time seen, in the spot's local time unless it has an offset"),
]
Days = Annotated[int, Field(ge=1, le=MAX_DAYS, description="Local calendar days, today included")]


def create_server(
    spots: Mapping[str, Spot],
    profiles: Mapping[str, Profile],
    client: OpenMeteo,
    log: Path,
) -> MCPServer:
    """Build the server. `log` is the database for observations and logged forecasts."""
    profile_list = "; ".join(f"{id_} ({p.description})" for id_, p in profiles.items())
    # Valid ids go in the tool schemas because clients may not show the model the instructions.
    SpotId = Annotated[str, Field(json_schema_extra={"enum": list(spots)})]
    ProfileId = Annotated[
        str,
        Field(
            description=f"Closest matching rider profile: {profile_list}",
            json_schema_extra={"enum": list(profiles)},
        ),
    ]
    server = MCPServer(
        "surf-mcp",
        instructions=(
            "Surf forecasts and rule-based verdicts from open wave and weather models. "
            "Report verdicts as given rather than re-scoring, and mention the model run time. "
            "Units: metres, seconds, km/h; directions are where swell or wind comes from. "
            "Tide heights are above mean sea level and are not for navigation. "
            f"Rider profiles: {profile_list}."
        ),
        log_level="WARNING",
    )

    @server.tool(annotations=READ_ONLY)
    def list_spots(region: str | None = None) -> SpotList:
        """List the configured surf spots and their active advisories, optionally by region."""
        regions = sorted({spot.region for spot in spots.values()})
        if region and _fold(region) not in map(_fold, regions):
            raise ToolError(f"unknown region {region!r}; choose from {', '.join(regions)}")
        return SpotList(
            generated_at=client.now(),
            rows=[
                _spot_info(spot, client)
                for spot in spots.values()
                if not region or _fold(spot.region) == _fold(region)
            ],
        )

    @server.tool(annotations=READ_ONLY)
    async def surf_forecast(
        spot_id: SpotId,
        days: Days = 3,
        step_hours: Annotated[int, Field(ge=1, le=24)] = 3,
        marine_model: Annotated[
            str, Field(description=f"One of: {', '.join(MARINE.models)}")
        ] = DEFAULT_MARINE_MODEL,
        weather_model: Annotated[
            str, Field(description=f"One of: {', '.join(WEATHER.models)}")
        ] = DEFAULT_WEATHER_MODEL,
    ) -> Forecast:
        """Swell, wind, rain and tide forecast for one spot, with no verdicts.

        Use best_sessions to find out when it is worth surfing.
        """
        spot = _get(spots, "spot", spot_id)
        with _tool_errors():
            return await client.forecast(spot, days, step_hours, marine_model, weather_model)

    @server.tool(annotations=READ_ONLY)
    async def tide_times(spot_id: SpotId, days: Days = 3) -> TideTimes:
        """High and low tides for one spot, in its local time. Not for navigation."""
        spot = _get(spots, "spot", spot_id)
        tz = ZoneInfo(spot.timezone)
        now = client.now().astimezone(tz)
        with _tool_errors():
            table = await client.upcoming_tides(spot)
        return TideTimes(
            spot=spot_id,
            generated_at=now,
            model_run=localise(table.run, tz),
            source=table.source,
            datum=table.datum,
            rows=events_on_days(table.events, tz, now.date(), days),
        )

    @server.tool(annotations=READ_ONLY)
    async def best_sessions(
        profile: ProfileId,
        days: Days = MAX_DAYS,
        spot_ids: list[SpotId] | None = None,
        window: Annotated[
            Window,
            Field(description="dawn is the first 3 daylight hours; am and pm split at noon"),
        ] = "any",
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
    ) -> BestSessions:
        """Rank upcoming daylight sessions for a rider profile, best first.

        Checks every configured spot unless spot_ids is given. No rows means nothing met
        the profile's limits: verdict_hours for each spot shows why.
        A tide that doesn't suit the spot lowers a verdict, but never rules a session out.
        """
        rider = _get(profiles, "profile", profile)
        chosen = [_get(spots, "spot", id_) for id_ in dict.fromkeys(spot_ids or spots)]
        with _tool_errors():
            return await sessions.best_sessions(client, chosen, profile, rider, days, window, limit)

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    async def log_observation(
        spot_id: SpotId,
        time: ObservedAt,
        surf_height_m: Annotated[
            float,
            Field(
                ge=0,
                le=15,
                description=(
                    "Typical wave face, trough to crest. If described by body height: ankle 0.2, "
                    "knee 0.5, waist 1.0, chest 1.3, head high 1.7, overhead 2.0, flat 0"
                ),
            ),
        ],
        wind_class: Annotated[WindClass | None, Field(description="Wind as seen")] = None,
        profile: ProfileId | None = None,
        verdict: Annotated[
            ObservedVerdict | None,
            Field(description="How it really was for the profile, which is then required"),
        ] = None,
        surfed: Annotated[bool, Field(description="False for just a look")] = False,
        notes: Annotated[
            str, Field(max_length=500, description="The person's own words, not a rewrite")
        ] = "",
    ) -> SavedObservation:
        """Save what the surf was really like, to check forecasts against.

        Only log what the person saw. Ask for the time or size if they didn't say, and
        leave other details empty. Logging the same spot and time again replaces the entry.
        """
        observed_at = _local(_get(spots, "spot", spot_id), time)
        if observed_at > client.now():
            raise ToolError("the observation time is in the future")
        if verdict and not profile:
            raise ToolError("a verdict needs a profile")
        if profile:
            _get(profiles, "profile", profile)
        observation = Observation(
            spot=spot_id,
            time=observed_at,
            surf_height_m=surf_height_m,
            wind_class=wind_class,
            profile=profile,
            verdict=verdict,
            surfed=surfed,
            notes=notes,
            logged_at=client.now().astimezone(observed_at.tzinfo),
        )
        tide_note = None
        try:
            table = await client.tides(spots[spot_id], observed_at, observed_at)
        except TideError as exc:
            tide_note = f"tide unavailable: {exc}"
        else:
            if tide := tide_at(table.events, observed_at):
                observation.tide_height_m = tide.height_m
                observation.tide_stage = tide.stage
                observation.tide_direction = tide.direction
            else:
                tide_note = "tide unavailable: no data for that time"
        with _storage(log) as db:
            replaced = observations.save(db, observation)
        return SavedObservation(replaced=replaced, observation=observation, tide_note=tide_note)

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def list_observations(
        spot_id: SpotId | None = None, limit: Annotated[int, Field(ge=1, le=100)] = 20
    ) -> ObservationList:
        """List logged observations, newest first, with what each wave model had forecast.

        A few observations can't show that a model or spot setting is wrong, so say how many
        there are when drawing conclusions.
        """
        if spot_id:
            _get(spots, "spot", spot_id)
        with _storage(log) as db:
            rows = observations.recent(db, spot_id, limit)
        return ObservationList(generated_at=client.now(), rows=rows)

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
        )
    )
    def delete_observation(spot_id: SpotId, time: ObservedAt) -> str:
        """Delete one observation logged by mistake. Use the exact time list_observations gives."""
        observed_at = _local(_get(spots, "spot", spot_id), time)
        with _storage(log) as db, db:
            if not observations.delete(db, spot_id, observed_at.isoformat()):
                raise ToolError(f"no observation at {spot_id} for {observed_at.isoformat()}")
        return f"Deleted the {spot_id} observation for {observed_at.isoformat()}"

    return server


def _local(spot: Spot, time: datetime) -> datetime:
    """The time in the spot's timezone, which is assumed if none was given."""
    tz = ZoneInfo(spot.timezone)
    local = time.astimezone(tz) if time.tzinfo else time.replace(tzinfo=tz)
    return local.replace(microsecond=0)


@contextmanager
def _storage(path: Path) -> Iterator[sqlite3.Connection]:
    try:
        with closing(observations.open_observations(path)) as db:
            yield db
    except (OSError, sqlite3.Error) as exc:
        raise ToolError(f"observation storage isn't available: {exc}") from exc


def _spot_info(spot: Spot, client: OpenMeteo) -> SpotInfo:
    today = client.now().astimezone(ZoneInfo(spot.timezone)).date()
    return SpotInfo(
        spot=spot.id,
        name=spot.name,
        region=spot.region,
        timezone=spot.timezone,
        type=spot.type,
        facing_deg=spot.facing_deg,
        hazards=spot.hazards,
        best_tide=spot.best_tide,
        best_tide_source=spot.best_tide_source,
        advisories=[
            SpotAdvisory(reason=a.reason, effect=a.effect, until=a.until)
            for a in active_advisories(spot, today)
        ],
    )


def _fold(text: str) -> str:
    """Ignore case and macrons, so "kapiti" matches "Kāpiti"."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def _get[T](items: Mapping[str, T], kind: str, item_id: str) -> T:
    if item_id not in items:
        raise ToolError(f"unknown {kind} {item_id!r}; choose from {', '.join(items)}")
    return items[item_id]


@contextmanager
def _tool_errors() -> Iterator[None]:
    """Show expected failures to the caller; the SDK hides the text of any other exception."""
    try:
        yield
    except (UpstreamError, TideError, ValueError) as exc:
        raise ToolError(str(exc)) from exc


def _load[T](load: Callable[[Path], T], path: Path) -> T:
    try:
        return load(path)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        sys.exit(f"error: can't load {path}: {exc}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve surf forecasts over MCP.")
    parser.add_argument(
        "--http",
        action="store_true",
        help="serve Streamable HTTP instead of stdio; needs SURF_MCP_TOKEN and SURF_MCP_HOST",
    )
    parser.add_argument("--bind", default="127.0.0.1", help="HTTP address (default: %(default)s)")
    parser.add_argument("--port", type=int, default=8000, help="HTTP port (default: %(default)s)")
    args = parser.parse_args()

    logging.getLogger("httpx").setLevel(logging.WARNING)  # its request logs include coordinates
    spots = _load(load_spots, spots_path())
    profiles = _load(load_profiles, profiles_path())
    server = create_server(spots, profiles, OpenMeteo(httpx.AsyncClient(timeout=15)), log_path())
    if not args.http:
        server.run("stdio")
        return
    try:
        app = create_app(
            server, os.environ.get("SURF_MCP_TOKEN", ""), os.environ.get("SURF_MCP_HOST", "")
        )
    except ValueError as exc:
        sys.exit(f"error: {exc}")
    uvicorn.run(app, host=args.bind, port=args.port, proxy_headers=False, server_header=False)
