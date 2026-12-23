import asyncio
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from mcp.client import Client

from surf_mcp.forecast_log import log_all
from surf_mcp.observations import open_observations
from surf_mcp.profiles import load_profiles
from surf_mcp.server import create_server
from surf_mcp.spots import load_spots

CONFIG = Path(__file__).parent.parent / "config"
SPOTS = load_spots(CONFIG / "spots.example.yaml")
PROFILES = load_profiles(CONFIG / "profiles.example.yaml")
SEEN = {"spot_id": "paekakariki", "time": "2026-12-23T09:10", "surf_height_m": 0.6}


@pytest.fixture
def path(tmp_path):
    return tmp_path / "forecasts.db"


@pytest.fixture
def call(upstream, path):
    server = create_server(SPOTS, PROFILES, upstream.client(), path)

    def call(tool: str, **arguments):
        async def go():
            async with Client(server) as client:
                return await client.call_tool(tool, arguments)

        return asyncio.run(go())

    return call


@pytest.fixture
def forecast_logged(upstream, path):
    """Forecasts logged the evening before, then the clock moves to 10:00 the next morning."""
    with closing(open_observations(path)) as db:
        asyncio.run(log_all(upstream.client(), [SPOTS["paekakariki"]], PROFILES, db))
    upstream.now += timedelta(hours=14)


def test_observation_is_matched_with_both_models(call, forecast_logged, path):
    saved = call("log_observation", **SEEN, profile="beginners", verdict="good", notes="knee high")
    assert not saved.is_error, saved.content
    (row,) = call("list_observations").structured_content["rows"]
    assert row["time"] == "2026-12-23T09:10:00+13:00"
    assert (row["verdict"], row["notes"], row["surfed"]) == ("good", "knee high", False)
    assert [f["marine_model"] for f in row["forecasts"]] == ["meteofrance_wave", "ncep_gfswave025"]

    with closing(open_observations(path)) as db:
        expected = db.execute(
            "SELECT surf_height_m FROM forecasts WHERE time = '2026-12-23T09:00:00+13:00'"
        ).fetchone()[0]
    forecast = row["forecasts"][0]
    assert forecast["surf_height_m"] == expected
    assert forecast["height_error_m"] == round(expected - 0.6, 2)
    assert forecast["verdict"] in {"skip", "good", "blown_out"}


def test_forecasts_made_after_the_observation_are_ignored(call, upstream, forecast_logged, path):
    upstream.bodies["marine_meta"]["last_run_initialisation_time"] += 43200
    with closing(open_observations(path)) as db:
        db.execute("UPDATE forecasts SET logged_at = '2026-12-23T09:30:00+13:00'")
        db.commit()
    call("log_observation", **SEEN)
    (row,) = call("list_observations").structured_content["rows"]
    assert row["forecasts"] == []


def test_works_without_a_forecast_log(call, upstream):
    upstream.now += timedelta(hours=14)
    call("log_observation", **SEEN)
    (row,) = call("list_observations").structured_content["rows"]
    assert row["forecasts"] == []


def test_logging_again_corrects_the_first_entry(call, upstream):
    upstream.now += timedelta(hours=14)
    assert call("log_observation", **SEEN).structured_content["replaced"] is False
    again = call("log_observation", **(SEEN | {"surf_height_m": 0.9}))
    assert again.structured_content["replaced"] is True
    (row,) = call("list_observations").structured_content["rows"]
    assert row["surf_height_m"] == 0.9


def test_list_filters_and_orders_newest_first(call, upstream):
    upstream.now += timedelta(hours=14)
    call("log_observation", **SEEN)
    call("log_observation", **(SEEN | {"time": "2026-12-22T18:00"}))
    call("log_observation", **(SEEN | {"spot_id": "lyall-bay"}))
    rows = call("list_observations", spot_id="paekakariki").structured_content["rows"]
    assert [datetime.fromisoformat(r["time"]).day for r in rows] == [23, 22]
    assert len(call("list_observations", limit=1).structured_content["rows"]) == 1


def test_delete(call, upstream):
    upstream.now += timedelta(hours=14)
    call("log_observation", **SEEN)
    key = {"spot_id": SEEN["spot_id"], "time": SEEN["time"]}
    assert not call("delete_observation", **key).is_error
    assert call("list_observations").structured_content["rows"] == []
    assert "no observation" in call("delete_observation", **key).content[0].text


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"time": "2026-12-25T09:00"}, "future"),
        ({"surf_height_m": -1}, "greater than or equal"),
        ({"spot_id": "nope"}, "choose from"),
        ({"verdict": "good"}, "profile"),
        ({"verdict": "good", "profile": "nope"}, "choose from"),
        ({"verdict": "closed", "profile": "beginners"}, "good"),
    ],
)
def test_bad_observations_are_refused(call, changes, message):
    result = call("log_observation", **({**SEEN, "time": "2026-12-22T18:00"} | changes))
    assert result.is_error
    assert message in result.content[0].text
    assert call("list_observations").structured_content["rows"] == []


def test_unwritable_storage_is_explained(upstream, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    server = create_server(SPOTS, PROFILES, upstream.client(), blocker / "forecasts.db")

    async def go():
        async with Client(server) as client:
            return await client.call_tool("list_observations", {})

    result = asyncio.run(go())
    assert result.is_error
    assert "storage" in result.content[0].text
