"""Store what the surf was really like, and match it with earlier forecasts.

Observations share the forecast log's database. There is one per spot and time,
so logging the same spot and time again corrects the first entry.
"""

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from surf_mcp.forecast_log import add_missing_columns, open_log
from surf_mcp.models import LoggedForecast, MatchedObservation, Observation

COLUMNS = tuple(Observation.model_fields)


def open_observations(path: Path) -> sqlite3.Connection:
    db = open_log(path)
    db.row_factory = sqlite3.Row
    db.execute(
        f"CREATE TABLE IF NOT EXISTS observations ({', '.join(COLUMNS)}, PRIMARY KEY (spot, time))"
    )
    add_missing_columns(db, "observations", COLUMNS)
    return db


def save(db: sqlite3.Connection, observation: Observation) -> bool:
    """Save an observation. Returns whether it replaced an earlier one."""
    values = observation.model_dump(mode="json")
    key = (values["spot"], values["time"])
    with db:
        replaced = delete(db, *key)
        db.execute(
            f"INSERT INTO observations ({', '.join(COLUMNS)}) "
            f"VALUES ({', '.join('?' * len(COLUMNS))})",
            [values[name] for name in COLUMNS],
        )
    return replaced


def delete(db: sqlite3.Connection, spot: str, time: str) -> bool:
    cursor = db.execute("DELETE FROM observations WHERE spot = ? AND time = ?", (spot, time))
    return cursor.rowcount > 0


def recent(db: sqlite3.Connection, spot: str | None, limit: int) -> list[MatchedObservation]:
    """Newest observations first, each with the forecasts made before it."""
    rows = db.execute("SELECT * FROM observations WHERE ? IS NULL OR spot = ?", (spot, spot))
    observations = sorted(
        (Observation.model_validate(dict(row)) for row in rows), key=lambda o: o.time, reverse=True
    )
    return [
        MatchedObservation(**o.model_dump(), forecasts=forecasts_before(db, o))
        for o in observations[:limit]
    ]


def forecasts_before(db: sqlite3.Connection, observation: Observation) -> list[LoggedForecast]:
    """For each wave model, the last forecast logged before the observation, for that hour."""
    nearest = (observation.time + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)
    latest: dict[str, sqlite3.Row] = {}
    for row in db.execute(
        "SELECT * FROM forecasts WHERE spot = ? AND time = ?",
        (observation.spot, nearest.isoformat()),
    ):
        logged_at = datetime.fromisoformat(row["logged_at"])
        best = latest.get(row["marine_model"])
        if logged_at <= observation.time and (
            best is None or logged_at > datetime.fromisoformat(best["logged_at"])
        ):
            latest[row["marine_model"]] = row
    return [_logged_forecast(latest[model], observation) for model in sorted(latest)]


def _logged_forecast(row: sqlite3.Row, observation: Observation) -> LoggedForecast:
    height = row["surf_height_m"]
    return LoggedForecast(
        marine_model=row["marine_model"],
        marine_run=row["marine_run"],
        weather_run=row["weather_run"],
        logged_at=row["logged_at"],
        swell_height_m=row["swell_height_m"],
        swell_period_s=row["swell_period_s"],
        swell_direction_deg=row["swell_direction_deg"],
        surf_height_m=height,
        height_error_m=None if height is None else round(height - observation.surf_height_m, 2),
        wind_speed_kmh=row["wind_speed_kmh"],
        wind_gust_kmh=row["wind_gust_kmh"],
        wind_class=row["wind_class"],
        verdict=json.loads(row["verdicts"]).get(observation.profile),
    )
