"""Print a forecast for one configured spot, optionally scored for a rider profile."""

import argparse
import asyncio
import sys
from collections.abc import Callable
from pathlib import Path

import httpx
import yaml

from surf_mcp.models import Forecast, ForecastRow, ModelRun, ScoredRow
from surf_mcp.profiles import load_profiles
from surf_mcp.scoring import score_forecast
from surf_mcp.settings import profiles_path, spots_path
from surf_mcp.sources.open_meteo import (
    DEFAULT_MARINE_MODEL,
    DEFAULT_WEATHER_MODEL,
    MARINE,
    MAX_DAYS,
    WEATHER,
    OpenMeteo,
    UpstreamError,
)
from surf_mcp.spots import Spot, load_spots


def _num(value: float | None, digits: int = 0) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def _run_line(label: str, run: ModelRun) -> str:
    line = (
        f"{label}: {run.model}, run {run.initialised_at.isoformat(timespec='minutes')}, "
        f"fetched {run.fetched_at.isoformat(timespec='minutes')}, "
        f"cell {run.grid_cell.lat:.3f}, {run.grid_cell.lon:.3f}"
    )
    return line + (" (new run still settling, may be the previous one)" if run.settling else "")


def _tide_line(forecast: Forecast) -> str:
    run = forecast.model_run.tide
    return _run_line("Tide   ", run) if run else f"Tide   : {forecast.tide.note}"


def _tide(row: ForecastRow) -> str:
    return f"{row.tide_stage} {row.tide_direction}" if row.tide_stage else "-"


def format_table(spot: Spot, forecast: Forecast) -> str:
    lines = [
        f"{spot.name} ({spot.timezone})",
        _run_line("Marine ", forecast.model_run.marine),
        _run_line("Weather", forecast.model_run.weather),
        _tide_line(forecast),
        "",
        (
            f"{'time':<16} {'surf m':>6} {'swell m':>7} {'per s':>5} {'dir':>4} {'comb m':>6} "
            f"{'wind':>5} {'gust':>5} {'dir':>4} {'class':<14} {'rain%':>5} {'tide m':>6} {'tide':<12}"
        ),
    ]
    lines += [
        f"{row.time:%a %d %b %H:%M} {_num(row.surf_height_m, 1):>6} {_num(row.swell_height_m, 1):>7} "
        f"{_num(row.swell_period_s):>5} {_num(row.swell_direction_deg):>4} "
        f"{_num(row.combined_height_m, 1):>6} {_num(row.wind_speed_kmh):>5} "
        f"{_num(row.wind_gust_kmh):>5} {_num(row.wind_direction_deg):>4} "
        f"{row.wind_class or '-':<14} {_num(row.precip_probability_pct):>5} "
        f"{_num(row.tide_height_m, 1):>6} {_tide(row):<12}"
        + (f"  {row.verdict}: {row.reason}" if isinstance(row, ScoredRow) else "")
        for row in forecast.rows
    ]
    lines += ["", f"Source: {forecast.source}"]
    if forecast.tide.source:
        lines.append(
            f"Tides: {forecast.tide.source}; metres above {forecast.tide.datum}, not for navigation"
        )
    return "\n".join(lines)


async def _fetch(spot: Spot, args: argparse.Namespace) -> Forecast:
    async with httpx.AsyncClient(timeout=15) as http:
        return await OpenMeteo(http).forecast(
            spot, args.days, args.step_hours, args.marine_model, args.weather_model
        )


def _pick[T](
    parser: argparse.ArgumentParser,
    load: Callable[[Path], dict[str, T]],
    path: Path,
    kind: str,
    item_id: str,
) -> T:
    """Load a config file and return one item, or exit with a usage error."""
    try:
        items = load(path)
    except FileNotFoundError:
        parser.error(f"{path} not found; copy config/{kind}s.example.yaml or pass its path")
    except (OSError, ValueError, yaml.YAMLError) as exc:
        parser.error(f"invalid {kind}s file {path}: {exc}")
    if item_id not in items:
        parser.error(f"unknown {kind} {item_id!r}; choose from {', '.join(items)}")
    return items[item_id]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spot", help="spot id from the config file")
    parser.add_argument("--days", type=int, choices=range(1, MAX_DAYS + 1), default=3)
    parser.add_argument("--step-hours", type=int, choices=(1, 3, 6), default=3)
    parser.add_argument("--marine-model", choices=MARINE.models, default=DEFAULT_MARINE_MODEL)
    parser.add_argument("--weather-model", choices=WEATHER.models, default=DEFAULT_WEATHER_MODEL)
    parser.add_argument("--profile", help="rider profile id to score each row for")
    parser.add_argument("--json", action="store_true", help="print the full response as JSON")
    parser.add_argument(
        "--config",
        type=Path,
        default=spots_path(),
        help="spots file (default: $SURF_MCP_SPOTS or config/spots.yaml)",
    )
    parser.add_argument(
        "--profiles-config",
        type=Path,
        default=profiles_path(),
        help="profiles file (default: $SURF_MCP_PROFILES or config/profiles.yaml)",
    )
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # Windows pipes default to a legacy code page

    spot = _pick(parser, load_spots, args.config, "spot", args.spot)
    profile = None
    if args.profile:
        profile = _pick(parser, load_profiles, args.profiles_config, "profile", args.profile)
    try:
        forecast = asyncio.run(_fetch(spot, args))
    except UpstreamError as exc:
        sys.exit(f"error: {exc}")
    if profile:
        forecast = score_forecast(spot, args.profile, profile, forecast)
    print(forecast.model_dump_json(indent=2) if args.json else format_table(spot, forecast))
