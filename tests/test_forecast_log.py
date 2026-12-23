import asyncio
import csv
import io
import json
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest

from surf_mcp.forecast_log import COLUMNS, export_csv, log_all, open_log
from surf_mcp.profiles import load_profiles
from surf_mcp.spots import load_spots

CONFIG = Path(__file__).parent.parent / "config"
SPOTS = load_spots(CONFIG / "spots.example.yaml")
PROFILES = load_profiles(CONFIG / "profiles.example.yaml")
SPOT = SPOTS["paekakariki"]


@pytest.fixture
def db(tmp_path):
    with closing(open_log(tmp_path / "new" / "forecasts.db")) as connection:
        yield connection


def log(client, db, *spots):
    return asyncio.run(log_all(client, spots, PROFILES, db))


def test_logs_each_wave_model_with_values_and_verdicts(upstream, db):
    client = upstream.client()
    added, problems = log(client, db, SPOT)
    assert added > 0
    assert problems == []
    models = db.execute("SELECT marine_model, count(*) FROM forecasts GROUP BY 1").fetchall()
    assert models == [("meteofrance_wave", added / 2), ("ncep_gfswave025", added / 2)]

    forecast = asyncio.run(client.forecast(SPOT, days=2, step_hours=1))
    row = next(r for r in forecast.rows if r.time.hour == 12)
    logged = db.execute(
        "SELECT swell_height_m, wind_class, verdicts, marine_run FROM forecasts "
        "WHERE time = ? AND marine_model = 'meteofrance_wave'",
        [row.time.isoformat()],
    ).fetchone()
    assert logged[:2] == (row.swell_height_m, row.wind_class)
    assert json.loads(logged[2]).keys() == PROFILES.keys()
    assert logged[3] == forecast.model_run.marine.initialised_at.isoformat()


def test_only_daylight_is_logged(upstream, db):
    log(upstream.client(), db, SPOT)
    hours = {int(time[11:13]) for (time,) in db.execute("SELECT time FROM forecasts")}
    assert min(hours) >= 5
    assert max(hours) <= 21


def test_same_run_is_logged_once_even_after_a_restart(upstream, db):
    first, _ = log(upstream.client(), db, SPOT)
    upstream.now += timedelta(hours=1)
    assert log(upstream.client(), db, SPOT) == (0, [])

    upstream.bodies["weather_meta"]["last_run_initialisation_time"] += 21600
    assert log(upstream.client(), db, SPOT)[0] > 0
    assert db.execute("SELECT count(*) FROM forecasts").fetchone()[0] > first


def test_settling_runs_wait_for_the_next_check(upstream, db):
    meta = upstream.bodies["marine_meta"]
    meta["last_run_availability_time"] = int(upstream.now.timestamp()) - 60
    client = upstream.client()
    assert log(client, db, SPOT) == (0, [])
    upstream.now += timedelta(hours=1)
    assert log(client, db, SPOT)[0] > 0


def test_one_failing_spot_does_not_stop_the_rest(upstream, db):
    upstream.fail_latitude = SPOTS["lyall-bay"].model_point.lat
    added, problems = log(upstream.client(), db, SPOTS["lyall-bay"], SPOT)
    assert added > 0
    assert len(problems) == 2  # one per wave model
    assert all(problem.startswith("lyall-bay") for problem in problems)


def test_export_is_csv_with_a_header(upstream, db):
    added, _ = log(upstream.client(), db, SPOT)
    out = io.StringIO()
    export_csv(db, out)
    rows = list(csv.DictReader(io.StringIO(out.getvalue())))
    assert len(rows) == added
    assert tuple(rows[0]) == COLUMNS
    assert json.loads(rows[0]["verdicts"]).keys() == PROFILES.keys()
