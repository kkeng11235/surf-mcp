"""Save each new forecast to SQLite, to compare with real sessions later.

Every spot is logged with each wave model. A forecast is stored once per pair of
marine and weather runs, so checking often adds nothing until a new run arrives.
"""

import argparse
import asyncio
import csv
import json
import logging
import os
import sqlite3
import sys
from collections.abc import Iterable, Mapping
from contextlib import closing
from pathlib import Path
from typing import TextIO

import httpx
import yaml

from surf_mcp.models import Forecast
from surf_mcp.profiles import Profile, load_profiles
from surf_mcp.scoring import score
from surf_mcp.settings import profiles_path, spots_path
from surf_mcp.sources.open_meteo import MARINE, MAX_DAYS, OpenMeteo, UpstreamError
from surf_mcp.spots import Spot, load_spots

CHECK_EVERY_SECONDS = 3600

ROW_COLUMNS = (
    "swell_height_m",
    "swell_period_s",
    "swell_direction_deg",
    "surf_height_m",
    "wind_wave_height_m",
    "combined_height_m",
    "wind_speed_kmh",
    "wind_gust_kmh",
    "wind_direction_deg",
    "wind_class",
    "precip_probability_pct",
    "weather_code",
    "tide_height_m",
    "tide_stage",
    "tide_direction",
)
KEY_COLUMNS = ("spot", "time", "marine_model", "marine_run", "weather_model", "weather_run")
COLUMNS = (*KEY_COLUMNS, "logged_at", *ROW_COLUMNS, "verdicts")


def log_path() -> Path:
    return Path(os.environ.get("SURF_MCP_LOG", "data/forecasts.db"))


def open_log(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute(
        f"CREATE TABLE IF NOT EXISTS forecasts ({', '.join(COLUMNS)}, "
        f"PRIMARY KEY ({', '.join(KEY_COLUMNS)}))"
    )
    add_missing_columns(db, "forecasts", COLUMNS)
    return db


def add_missing_columns(db: sqlite3.Connection, table: str, columns: Iterable[str]) -> None:
    """Bring a table made by an older version up to date. Its old rows get nulls."""
    for name in columns:
        if name in _columns(db, table):
            continue
        try:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name}")
        except sqlite3.OperationalError:
            # The server and the forecast log may both be updating the same file.
            if name not in _columns(db, table):
                raise


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def save(
    db: sqlite3.Connection, spot: Spot, profiles: Mapping[str, Profile], forecast: Forecast
) -> int:
    """Store the daylight rows not already logged for these runs, and return how many."""
    marine, weather = forecast.model_run.marine, forecast.model_run.weather
    records = []
    for row in forecast.rows:
        if not row.is_daylight:
            continue
        verdicts = {id_: score(spot, profile, row)[0] for id_, profile in profiles.items()}
        values = row.model_dump(mode="json")
        records.append(
            (
                spot.id,
                row.time.isoformat(),
                marine.model,
                marine.initialised_at.isoformat(),
                weather.model,
                weather.initialised_at.isoformat(),
                forecast.generated_at.isoformat(timespec="seconds"),
                *(values[name] for name in ROW_COLUMNS),
                json.dumps(verdicts),
            )
        )
    before = db.total_changes
    with db:
        db.executemany(
            f"INSERT OR IGNORE INTO forecasts ({', '.join(COLUMNS)}) "
            f"VALUES ({', '.join('?' * len(COLUMNS))})",
            records,
        )
    return db.total_changes - before


async def log_all(
    client: OpenMeteo,
    spots: Iterable[Spot],
    profiles: Mapping[str, Profile],
    db: sqlite3.Connection,
) -> tuple[int, list[str]]:
    """Log every spot and wave model. Returns the rows added and any problems."""
    added, problems = 0, []
    for spot in spots:
        for model in MARINE.models:
            try:
                forecast = await client.forecast(
                    spot, days=MAX_DAYS, step_hours=1, marine_model=model
                )
            except UpstreamError as exc:
                problems.append(f"{spot.id} {model}: {exc}")
                continue
            # While a run settles, its data may still be from the previous run.
            # The next check will pick it up.
            if forecast.model_run.marine.settling or forecast.model_run.weather.settling:
                continue
            added += save(db, spot, profiles, forecast)
    return added, problems


def export_csv(db: sqlite3.Connection, out: TextIO) -> None:
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    writer.writerows(
        db.execute(f"SELECT {', '.join(COLUMNS)} FROM forecasts ORDER BY spot, time, logged_at")
    )


async def _run(
    spots: Mapping[str, Spot], profiles: Mapping[str, Profile], db: sqlite3.Connection, once: bool
) -> bool:
    async with httpx.AsyncClient(timeout=15) as http:
        client = OpenMeteo(http)
        while True:
            added, problems = await log_all(client, spots.values(), profiles, db)
            print(f"{client.now():%Y-%m-%dT%H:%M}Z added {added} rows", flush=True)
            for problem in problems:
                print(f"  {problem}", file=sys.stderr, flush=True)
            if once:
                return not problems
            await asyncio.sleep(CHECK_EVERY_SECONDS)


def main() -> None:
    parser = argparse.ArgumentParser(description="Keep a log of forecasts in $SURF_MCP_LOG.")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="check for new forecasts every hour")
    run.add_argument("--once", action="store_true", help="check once and exit")
    commands.add_parser("export", help="print the whole log as CSV")
    args = parser.parse_args()

    path = log_path()
    if args.command == "export":
        if not path.exists():
            sys.exit(f"error: no log at {path}")
        sys.stdout.reconfigure(encoding="utf-8")
        with closing(open_log(path)) as db:
            export_csv(db, sys.stdout)
        return

    logging.getLogger("httpx").setLevel(logging.WARNING)  # its request logs include coordinates
    try:
        spots, profiles = load_spots(spots_path()), load_profiles(profiles_path())
    except (OSError, ValueError, yaml.YAMLError) as exc:
        sys.exit(f"error: can't load config: {exc}")
    with closing(open_log(path)) as db:
        if not asyncio.run(_run(spots, profiles, db, args.once)):
            sys.exit(1)
