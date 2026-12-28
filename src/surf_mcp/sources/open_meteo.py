"""Open-Meteo marine and weather client.

Forecast responses don't say which model run they came from, so the run is read
from each model's metadata endpoint first. That only works for a named model,
which is why `best_match` is not supported.
"""

import asyncio
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from surf_mcp.models import (
    Forecast,
    ForecastRow,
    ModelRuns,
    TideInfo,
)
from surf_mcp.runs import GridCell, ModelRun
from surf_mcp.scoring import classify_wind, surf_height
from surf_mcp.sources.open_meteo_api import OpenMeteoApi, UpstreamError, utc_now
from surf_mcp.sources.open_meteo_tides import OpenMeteoTides
from surf_mcp.spots import Point, Spot
from surf_mcp.tides import TideError, TideProvider, TideTable, local_midnight, tide_at

MAX_DAYS = 7
DEFAULT_MARINE_MODEL = "meteofrance_wave"
DEFAULT_WEATHER_MODEL = "ecmwf_ifs"


@dataclass(frozen=True)
class Endpoint:
    host: str
    path: str
    models: dict[str, str]  # model id -> name used in the attribution
    fields: dict[str, str]  # upstream variable -> ForecastRow field
    required: str  # variable that must have data somewhere in the response


MARINE = Endpoint(
    host="https://marine-api.open-meteo.com",
    path="/v1/marine",
    models={
        "meteofrance_wave": "MeteoFrance MFWAM",
        "ncep_gfswave025": "NCEP GFS Wave",
    },
    fields={
        "swell_wave_height": "swell_height_m",
        "swell_wave_period": "swell_period_s",
        "swell_wave_direction": "swell_direction_deg",
        "wind_wave_height": "wind_wave_height_m",
        "wave_height": "combined_height_m",
    },
    required="swell_wave_height",
)
WEATHER = Endpoint(
    host="https://api.open-meteo.com",
    path="/v1/forecast",
    models={"ecmwf_ifs": "ECMWF IFS", "ecmwf_ifs025": "ECMWF IFS 0.25°"},
    fields={
        "wind_speed_10m": "wind_speed_kmh",
        "wind_gusts_10m": "wind_gust_kmh",
        "wind_direction_10m": "wind_direction_deg",
        "precipitation_probability": "precip_probability_pct",
        "weather_code": "weather_code",
        "is_day": "is_daylight",
    },
    required="wind_speed_10m",
)


@dataclass(frozen=True)
class _Series:
    run: ModelRun
    start: date
    values: dict[datetime, dict[str, Any]]  # UTC time -> ForecastRow fields


def attribution(
    marine_model: str = DEFAULT_MARINE_MODEL, weather_model: str = DEFAULT_WEATHER_MODEL
) -> str:
    return (
        f"Open-Meteo.com ({MARINE.models[marine_model]}, "
        f"{WEATHER.models[weather_model]}), CC BY 4.0"
    )


class OpenMeteo:
    """Fetches forecasts, caching each model and point until a new run or a new local day."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        now: Callable[[], datetime] = utc_now,
        tides: TideProvider | None = None,
    ) -> None:
        self._api = OpenMeteoApi(http, now)
        self._tides = tides or OpenMeteoTides(http, now)
        self.now = now
        self._series: dict[tuple[str, str, float, float, str], _Series] = {}
        # One lock per cache key, so simultaneous requests share one upstream call.
        self._locks: defaultdict[tuple, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def forecast(
        self,
        spot: Spot,
        days: int = 3,
        step_hours: int = 3,
        marine_model: str = DEFAULT_MARINE_MODEL,
        weather_model: str = DEFAULT_WEATHER_MODEL,
        include_past: bool = False,
    ) -> Forecast:
        """Forecast for `days` local calendar days, starting from the current step today.

        `include_past` starts from midnight instead.
        """
        if not 1 <= days <= MAX_DAYS:
            raise ValueError(f"days must be between 1 and {MAX_DAYS}")
        if not 1 <= step_hours <= 24:
            raise ValueError("step_hours must be between 1 and 24")

        marine, weather, tides = await asyncio.gather(
            self._get_series(MARINE, marine_model, spot.model_point, spot.timezone),
            self._get_series(WEATHER, weather_model, spot.location, spot.timezone),
            self._try_tides(spot),
        )
        tz = ZoneInfo(spot.timezone)
        tide_table = tides if isinstance(tides, TideTable) else None
        now = self.now()
        last_day = now.astimezone(tz).date() + timedelta(days=days - 1)
        rows = []
        for time in sorted(marine.values.keys() & weather.values.keys()):
            local = time.astimezone(tz)
            is_past = not include_past and time <= now - timedelta(hours=step_hours)
            if is_past or local.date() > last_day or local.hour % step_hours:
                continue
            swell, wind = marine.values[time], weather.values[time]
            rain = _max_until_next_row(weather.values, time, step_hours)
            rows.append(
                ForecastRow(
                    time=local,
                    surf_height_m=surf_height(
                        spot, swell["swell_height_m"], swell["swell_direction_deg"]
                    ),
                    wind_class=classify_wind(
                        wind["wind_speed_kmh"], wind["wind_direction_deg"], spot.facing_deg
                    ),
                    **swell,
                    **(wind | {"precip_probability_pct": rain}),
                    **_tide_fields(tide_table, time, tz),
                )
            )

        return Forecast(
            spot=spot.id,
            generated_at=now.astimezone(tz),
            model_run=ModelRuns(
                marine=localise(marine.run, tz),
                weather=localise(weather.run, tz),
                tide=localise(tide_table.run, tz) if tide_table else None,
            ),
            source=attribution(marine_model, weather_model),
            tide=TideInfo(datum=tide_table.datum, source=tide_table.source)
            if tide_table
            else TideInfo(note=f"tides unavailable: {tides}"),
            rows=rows,
        )

    async def upcoming_tides(self, spot: Spot) -> TideTable:
        """Tides for the longest forecast period, so that every request shares one fetch."""
        tz = ZoneInfo(spot.timezone)
        today = self.now().astimezone(tz).date()
        end = today + timedelta(days=MAX_DAYS)
        return await self.tides(spot, local_midnight(today, tz), local_midnight(end, tz))

    async def tides(self, spot: Spot, start: datetime, end: datetime) -> TideTable:
        point = spot.model_point
        return await self._tides.tides(point.lat, point.lon, start, end)

    async def _try_tides(self, spot: Spot) -> TideTable | TideError:
        """Tides, or the reason there are none. A forecast is still useful without them."""
        try:
            return await self.upcoming_tides(spot)
        except TideError as exc:
            return exc

    async def _get_series(
        self, endpoint: Endpoint, model: str, point: Point, timezone: str
    ) -> _Series:
        if model not in endpoint.models:
            raise ValueError(f"unknown model {model!r}; choose from {', '.join(endpoint.models)}")
        key = (endpoint.path, model, point.lat, point.lon, timezone)
        async with self._locks[key]:
            return await self._load_series(endpoint, model, point, timezone, key)

    async def _load_series(
        self, endpoint: Endpoint, model: str, point: Point, timezone: str, key: tuple
    ) -> _Series:
        # The run must be read before the data. The other way round, a run
        # published in between would label old data as new.
        run = await self._api.get_run(endpoint.host, model)
        start = self.now().astimezone(ZoneInfo(timezone)).date()
        cached = self._series.get(key)
        if cached and cached.start == start and cached.run.initialised_at == run.initialised_at:
            return cached

        data = await self._api.get_json(
            endpoint.host + endpoint.path,
            {
                "latitude": point.lat,
                "longitude": point.lon,
                "models": model,
                "hourly": ",".join(endpoint.fields),
                "timezone": timezone,
                "timeformat": "unixtime",
                "start_date": start.isoformat(),
                "end_date": (start + timedelta(days=MAX_DAYS - 1)).isoformat(),
            },
        )
        fetched_at = self.now()
        settling = run.settling_at(fetched_at)
        try:
            series = _Series(
                run=ModelRun(
                    model=model,
                    initialised_at=run.initialised_at,
                    available_at=run.available_at,
                    fetched_at=fetched_at,
                    settling=settling,
                    grid_cell=GridCell(lat=data["latitude"], lon=data["longitude"]),
                ),
                start=start,
                values=_parse_hourly(endpoint, data["hourly"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise UpstreamError(f"unexpected {model} response from Open-Meteo") from exc
        if all(row[endpoint.fields[endpoint.required]] is None for row in series.values.values()):
            raise UpstreamError(
                f"{model} has no {endpoint.required} at {point.lat}, {point.lon}; "
                "the grid cell may be on land"
            )
        if not settling:
            self._series[key] = series
        return series


def _parse_hourly(endpoint: Endpoint, hourly: dict[str, list[Any]]) -> dict[datetime, dict]:
    times = [datetime.fromtimestamp(t, UTC) for t in hourly["time"]]
    columns = [hourly[name] for name in endpoint.fields]
    names = list(endpoint.fields.values())
    return {
        time: dict(zip(names, row, strict=True)) for time, *row in zip(times, *columns, strict=True)
    }


def _max_until_next_row(
    values: dict[datetime, dict], time: datetime, step_hours: int
) -> float | None:
    """Highest hourly rain chance from this row to the next, so steps can't hide rain."""
    hours = (time + timedelta(hours=h) for h in range(step_hours + 1))
    chances = [values[hour]["precip_probability_pct"] for hour in hours if hour in values]
    return max((c for c in chances if c is not None), default=None)


def _tide_fields(table: TideTable | None, time: datetime, tz: ZoneInfo) -> dict[str, Any]:
    tide = tide_at(table.events, time) if table else None
    if tide is None:
        return {}
    nearest = tide.nearest.model_copy(update={"time": tide.nearest.time.astimezone(tz)})
    return {
        "tide_height_m": tide.height_m,
        "tide_stage": tide.stage,
        "tide_direction": tide.direction,
        "nearest_tide": nearest,
    }


def localise(run: ModelRun, tz: ZoneInfo) -> ModelRun:
    return run.model_copy(
        update={
            name: getattr(run, name).astimezone(tz)
            for name in ("initialised_at", "available_at", "fetched_at")
        }
    )
