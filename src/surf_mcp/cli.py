"""Print a forecast for one configured spot."""

import argparse
import asyncio
import os
import sys
from pathlib import Path

import httpx
import yaml

from surf_mcp.models import Forecast, ModelRun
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


def format_table(spot: Spot, forecast: Forecast) -> str:
    lines = [
        f"{spot.name} ({spot.timezone})",
        _run_line("Marine ", forecast.model_run.marine),
        _run_line("Weather", forecast.model_run.weather),
        "",
        (
            f"{'time':<16} {'swell m':>7} {'per s':>5} {'dir':>4} {'comb m':>6} "
            f"{'wind':>5} {'gust':>5} {'dir':>4} {'rain%':>5}"
        ),
    ]
    lines += [
        f"{row.time:%a %d %b %H:%M} {_num(row.swell_height_m, 1):>7} "
        f"{_num(row.swell_period_s):>5} {_num(row.swell_direction_deg):>4} "
        f"{_num(row.combined_height_m, 1):>6} {_num(row.wind_speed_kmh):>5} "
        f"{_num(row.wind_gust_kmh):>5} {_num(row.wind_direction_deg):>4} "
        f"{_num(row.precip_probability_pct):>5}"
        for row in forecast.rows
    ]
    return "\n".join([*lines, "", f"Source: {forecast.source}"])


async def _fetch(spot: Spot, args: argparse.Namespace) -> Forecast:
    async with httpx.AsyncClient(timeout=15) as http:
        return await OpenMeteo(http).forecast(
            spot, args.days, args.step_hours, args.marine_model, args.weather_model
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spot", help="spot id from the config file")
    parser.add_argument("--days", type=int, choices=range(1, MAX_DAYS + 1), default=3)
    parser.add_argument("--step-hours", type=int, choices=(1, 3, 6), default=3)
    parser.add_argument("--marine-model", choices=MARINE.models, default=DEFAULT_MARINE_MODEL)
    parser.add_argument("--weather-model", choices=WEATHER.models, default=DEFAULT_WEATHER_MODEL)
    parser.add_argument("--json", action="store_true", help="print the full response as JSON")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(os.environ.get("SURF_MCP_SPOTS", "config/spots.yaml")),
        help="spots file (default: $SURF_MCP_SPOTS or config/spots.yaml)",
    )
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # Windows pipes default to a legacy code page

    try:
        spots = load_spots(args.config)
    except FileNotFoundError:
        parser.error(f"{args.config} not found; copy config/spots.example.yaml or pass --config")
    except (OSError, ValueError, yaml.YAMLError) as exc:
        parser.error(f"invalid spots file {args.config}: {exc}")
    if args.spot not in spots:
        parser.error(f"unknown spot {args.spot!r}; choose from {', '.join(spots)}")

    spot = spots[args.spot]
    try:
        forecast = asyncio.run(_fetch(spot, args))
    except UpstreamError as exc:
        sys.exit(f"error: {exc}")
    print(forecast.model_dump_json(indent=2) if args.json else format_table(spot, forecast))
