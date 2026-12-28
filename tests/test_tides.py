import asyncio
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from math import cos, pi
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from mcp.client import Client

from surf_mcp.cli import format_table
from surf_mcp.forecast_log import log_all, open_log
from surf_mcp.models import ForecastRow, Verdict, WindClass
from surf_mcp.observations import open_observations
from surf_mcp.profiles import load_profiles
from surf_mcp.scoring import score
from surf_mcp.server import create_server
from surf_mcp.sessions import best_sessions
from surf_mcp.sources import open_meteo_tides
from surf_mcp.sources.open_meteo_tides import OpenMeteoTides
from surf_mcp.spots import load_spots
from surf_mcp.tides import (
    TideDirection,
    TideError,
    TideEvent,
    TideStage,
    events_on_days,
    find_events,
    stage_for,
    tide_at,
)

CONFIG = Path(__file__).parent.parent / "config"
SPOTS = load_spots(CONFIG / "spots.example.yaml")
PROFILES = load_profiles(CONFIG / "profiles.example.yaml")
SPOT = SPOTS["paekakariki"]
NZ = ZoneInfo("Pacific/Auckland")
LOW = TideEvent(time=datetime(2026, 12, 28, 0, tzinfo=UTC), kind="low", height_m=-0.6)
HIGH = TideEvent(time=datetime(2026, 12, 28, 6, tzinfo=UTC), kind="high", height_m=1.0)
NEXT_LOW = TideEvent(time=datetime(2026, 12, 28, 12, tzinfo=UTC), kind="low", height_m=-0.4)
EVENTS = [LOW, HIGH, NEXT_LOW]


# Tide at any time


def test_exact_at_high_and_low():
    for event, fraction in ((LOW, 0), (HIGH, 1), (NEXT_LOW, 0)):
        tide = tide_at(EVENTS, event.time)
        assert (tide.height_m, tide.fraction, tide.stage) == (event.height_m, fraction, event.kind)


def test_halfway_in_height_at_the_midpoint_in_time():
    rising = tide_at(EVENTS, LOW.time + timedelta(hours=3))
    assert rising.height_m == pytest.approx(0.2)
    assert rising.fraction == pytest.approx(0.5)
    falling = tide_at(EVENTS, HIGH.time + timedelta(hours=3))
    assert falling.height_m == pytest.approx(0.3)


def test_direction():
    assert tide_at(EVENTS, LOW.time + timedelta(hours=1)).direction is TideDirection.RISING
    assert tide_at(EVENTS, HIGH.time + timedelta(hours=1)).direction is TideDirection.FALLING


def test_nearest_tide():
    assert tide_at(EVENTS, LOW.time + timedelta(hours=2)).nearest == LOW
    assert tide_at(EVENTS, LOW.time + timedelta(hours=4)).nearest == HIGH


def test_no_guess_outside_the_known_tides():
    assert tide_at(EVENTS, LOW.time - timedelta(minutes=1)) is None
    assert tide_at(EVENTS, NEXT_LOW.time + timedelta(minutes=1)) is None
    assert tide_at([], LOW.time) is None


@pytest.mark.parametrize(
    ("fraction", "stage"),
    [(0, "low"), (0.333, "low"), (1 / 3, "mid"), (0.5, "mid"), (2 / 3, "mid"), (0.667, "high")],
)
def test_stage_boundaries(fraction, stage):
    assert stage_for(fraction) == stage


# Local times


@pytest.mark.parametrize(
    ("utc", "local"),
    [
        # Clocks go forward: 02:00 NZST becomes 03:00 NZDT on 27 September 2026
        (datetime(2026, 9, 26, 13, 59, tzinfo=UTC), "2026-09-27T01:59:00+12:00"),
        (datetime(2026, 9, 26, 14, 0, tzinfo=UTC), "2026-09-27T03:00:00+13:00"),
        # Clocks go back: 03:00 NZDT becomes 02:00 NZST on 4 April 2027
        (datetime(2027, 4, 3, 13, 30, tzinfo=UTC), "2027-04-04T02:30:00+13:00"),
        (datetime(2027, 4, 3, 14, 30, tzinfo=UTC), "2027-04-04T02:30:00+12:00"),
        # A different date in New Zealand
        (datetime(2026, 12, 27, 13, 44, tzinfo=UTC), "2026-12-28T02:44:00+13:00"),
    ],
)
def test_local_times_and_dates(utc, local):
    event = TideEvent(time=utc, kind="low", height_m=0)
    day = date.fromisoformat(local[:10])
    assert [e.time.isoformat() for e in events_on_days([event], NZ, day, 1)] == [local]
    assert events_on_days([event], NZ, day - timedelta(days=1), 1) == []


@pytest.mark.parametrize("start", [datetime(2026, 9, 26, 11), datetime(2027, 4, 3, 11)])
def test_interpolation_across_a_clock_change(start):
    start = start.replace(tzinfo=UTC)
    events = [
        TideEvent(time=start.astimezone(NZ), kind="low", height_m=0),
        TideEvent(time=(start + timedelta(hours=6)).astimezone(NZ), kind="high", height_m=1),
    ]
    assert tide_at(events, (start + timedelta(hours=3)).astimezone(NZ)).height_m == 0.5


# Finding high and low tides


def hourly(height, hours=48):
    return [(LOW.time + timedelta(hours=h), height(h)) for h in range(hours)]


def test_turning_points_between_samples():
    period, offset = 12.42, 0.4
    found = find_events(hourly(lambda h: -cos(2 * pi * (h - offset) / period)))
    assert [e.kind for e in found[:4]] == ["high", "low", "high", "low"]
    for i, event in enumerate(found, start=1):
        expected = LOW.time + timedelta(hours=offset + i * period / 2)
        assert abs(event.time - expected) < timedelta(minutes=3)
        assert abs(event.height_m) == pytest.approx(1, abs=0.01)


def test_ripples_and_flat_tops_are_not_extra_tides():
    heights = [0, 1, 2, 3, 3, 2, 1, 1, 0, -1, 0, -0.9, -1.2, 0, 1, 2, 1]
    found = find_events(hourly(lambda h: heights[h], len(heights)))
    assert [e.kind for e in found] == ["high", "low", "high"]


# Open-Meteo source


def fetch(source, start=LOW.time, end=LOW.time):
    return asyncio.run(source.tides(-41.0, 174.9, start, end))


@pytest.fixture
def source(upstream):
    http = httpx.AsyncClient(transport=httpx.MockTransport(upstream.handle))
    return OpenMeteoTides(http, now=lambda: upstream.now)


def test_recorded_response(source, upstream):
    table = fetch(source)
    assert table.datum == "mean sea level"
    assert table.run.initialised_at.isoformat() == "2026-12-21T00:00:00+00:00"
    kinds = [e.kind for e in table.events]
    assert all(a != b for a, b in pairwise(kinds))
    gaps = [b.time - a.time for a, b in pairwise(table.events)]
    assert timedelta(hours=4) < min(gaps) < max(gaps) < timedelta(hours=9)


def test_requests_13_hours_either_side(upstream):
    requests = []

    def handle(request):
        requests.append(request)
        return upstream.handle(request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    start = datetime(2026, 12, 22, 12, tzinfo=UTC)
    fetch(OpenMeteoTides(http, now=lambda: upstream.now), start, start)
    params = requests[-1].url.params
    assert (params["start_date"], params["end_date"]) == ("2026-12-21", "2026-12-23")


def test_cached_until_a_new_run(source, upstream):
    fetch(source)
    fetch(source)
    assert upstream.tide_calls == 2  # metadata and data
    upstream.now += timedelta(minutes=6)
    upstream.bodies["tide_meta"]["last_run_initialisation_time"] += 86400
    fetch(source)
    assert upstream.tide_calls == 4


@pytest.mark.parametrize(("header", "seconds"), [({"Retry-After": "120"}, 120), ({}, 60)])
def test_rate_limit_is_respected(source, upstream, header, seconds):
    upstream.tide_failure = httpx.Response(429, headers=header)
    with pytest.raises(TideError, match="rate limit"):
        fetch(source)
    upstream.tide_failure = None
    upstream.now += timedelta(seconds=seconds - 1)
    with pytest.raises(TideError, match="rate limit"):
        fetch(source)
    assert upstream.tide_calls == 1
    upstream.now += timedelta(seconds=1)
    assert fetch(source).events


@pytest.mark.parametrize(
    "failure", [httpx.ReadTimeout("slow"), httpx.Response(400, text="bad"), httpx.Response(500)]
)
def test_failures_are_tide_errors(source, upstream, failure):
    upstream.tide_failure = failure
    with pytest.raises(TideError):
        fetch(source)


def test_slow_responses_are_abandoned(monkeypatch):
    async def hang(_):
        await asyncio.Event().wait()

    monkeypatch.setattr(open_meteo_tides, "TIMEOUT_SECONDS", 0.01)
    http = httpx.AsyncClient(transport=httpx.MockTransport(hang))
    with pytest.raises(TideError, match="too long"):
        fetch(OpenMeteoTides(http))


def test_land_and_gaps_are_errors(source, upstream):
    hourly = upstream.bodies["tide"]["hourly"]
    values = hourly["sea_level_height_msl"]
    hourly["sea_level_height_msl"] = [*values[:50], None, *values[51:]]
    with pytest.raises(TideError, match="gaps"):
        fetch(source)
    hourly["sea_level_height_msl"] = [None] * len(values)
    with pytest.raises(TideError, match="on land"):
        fetch(source)


# Verdicts


def row(stage, height=1.5, **changes) -> ForecastRow:
    values = {
        "time": datetime(2026, 12, 28, 15, tzinfo=NZ),
        "swell_height_m": height,
        "swell_period_s": 10,
        "swell_direction_deg": 270,
        "surf_height_m": height,
        "wind_wave_height_m": 0,
        "combined_height_m": height,
        "wind_speed_kmh": 10,
        "wind_gust_kmh": 20,
        "wind_direction_deg": 90,
        "wind_class": WindClass.OFFSHORE,
        "precip_probability_pct": 0,
        "weather_code": 0,
        "is_daylight": True,
        "tide_stage": stage,
        "tide_direction": "rising" if stage else None,
    }
    if stage in {"low", "high"}:
        at = datetime(2026, 12, 28, 15, 25, tzinfo=NZ)
        values["nearest_tide"] = TideEvent(time=at, kind=stage, height_m=0)
    return ForecastRow(**(values | changes))


LYALL = SPOTS["lyall-bay"]  # low tide only
LONGBOARD = PROFILES["intermediate_longboard"]


@pytest.mark.parametrize(
    ("stage", "height", "expected"),
    [
        ("low", 1.5, Verdict.GOOD),
        ("high", 1.5, Verdict.OK),
        ("mid", 1.9, Verdict.MARGINAL),
        (None, 1.5, Verdict.GOOD),  # unavailable, so not penalised
        ("low", 0.5, Verdict.SKIP),  # a good tide can't rescue it
        ("low", 2.5, Verdict.TOO_BIG),
    ],
)
def test_tide_lowers_verdicts_one_step(stage, height, expected):
    assert score(LYALL, LONGBOARD, row(stage, height))[0] is expected


def test_good_tide_does_not_beat_the_wind():
    assert score(LYALL, LONGBOARD, row("low", wind_speed_kmh=60))[0] is Verdict.BLOWN_OUT


def test_marginal_is_never_ruled_out():
    small = row("high", 0.9, swell_period_s=12)
    assert score(LYALL, LONGBOARD, small)[0] is Verdict.MARGINAL


@pytest.mark.parametrize("height", [0.5, 0.9, 1.5, 1.9, 2.5])
def test_all_tides_spots_are_unaffected(height):
    verdicts = {score(SPOT, LONGBOARD, row(s, height))[0] for s in (None, "low", "mid", "high")}
    assert len(verdicts) == 1


def test_reasons_mention_the_tide():
    def reason(spot, stage):
        return score(spot, LONGBOARD, row(stage))[1]

    assert reason(LYALL, "low").endswith("; low tide 3:25pm, suits Lyall Bay")
    assert reason(LYALL, "high").endswith("; high tide 3:25pm, but Lyall Bay is better at low tide")
    assert reason(LYALL, None).endswith("; tide not checked")
    assert reason(SPOT, "mid").endswith("; mid tide, rising")
    assert "tide" not in reason(SPOT, None)


# Forecasts, sessions and tools


def sessions(upstream, spot):
    easy = LONGBOARD.model_copy(
        update={
            "height_m": LONGBOARD.height_m.model_copy(
                update={"min": 0, "ideal_max": 9, "hard_max": 9}
            ),
            "period_s": LONGBOARD.period_s.model_copy(update={"min": 0}),
            "wind_kmh": LONGBOARD.wind_kmh.model_copy(
                update={"any_direction_max": 200, "offshore_max": 200, "gust_max": None}
            ),
        }
    )
    return asyncio.run(best_sessions(upstream.client(), [spot], "easy", easy, 7, "any", 50))


def test_sessions_prefer_the_right_tide_without_losing_hours(upstream):
    any_tide = sessions(upstream, SPOT)
    low_only = sessions(upstream, SPOT.model_copy(update={"best_tide": [TideStage.LOW]}))
    hours = any_tide.spots[0].verdict_hours
    assert hours.keys() == {Verdict.GOOD}
    lowered = low_only.spots[0].verdict_hours
    assert lowered.keys() == {Verdict.GOOD, Verdict.OK}
    assert sum(lowered.values()) == sum(hours.values())
    for session in low_only.rows:
        assert (session.tide_stages == ["low"]) == (session.verdict is Verdict.GOOD)
    assert "SMOC" in low_only.tide_source


def test_sessions_without_tides_match_an_all_tides_spot(upstream):
    expected = sessions(upstream, SPOT)
    upstream.tide_failure = httpx.Response(500)
    result = sessions(upstream, SPOT.model_copy(update={"best_tide": [TideStage.LOW]}))
    assert result.spots[0].verdict_hours == expected.spots[0].verdict_hours
    assert "tides unavailable" in result.spots[0].tide_note
    assert result.tide_source is None


@pytest.fixture
def path(tmp_path):
    return tmp_path / "forecasts.db"


@pytest.fixture
def call(upstream, path):
    server = create_server(SPOTS, PROFILES, upstream.client(), path)

    def call(tool, **arguments):
        async def go():
            async with Client(server) as client:
                return await client.call_tool(tool, arguments)

        result = asyncio.run(go())
        return result.content[0].text if result.is_error else result.structured_content

    return call


def test_forecast_rows_have_tides(call):
    body = call("surf_forecast", spot_id="paekakariki")
    assert all(r["tide_stage"] and r["tide_direction"] for r in body["rows"])
    assert all(-1.5 < r["tide_height_m"] < 1.5 for r in body["rows"])
    assert "nearest_tide" not in body["rows"][0]
    assert body["model_run"]["tide"]["model"] == "meteofrance_currents"
    assert body["tide"]["datum"] == "mean sea level"


def test_only_tide_fields_change_when_tides_are_unavailable(call, upstream):
    upstream.tide_failure = httpx.ConnectTimeout("slow")
    without = call("surf_forecast", spot_id="paekakariki")
    assert all(r["tide_height_m"] is None and r["tide_stage"] is None for r in without["rows"])
    assert "tides unavailable" in without["tide"]["note"]
    upstream.tide_failure = None
    with_tides = call("surf_forecast", spot_id="paekakariki")
    for a, b in zip(without["rows"], with_tides["rows"], strict=True):
        assert {k: v for k, v in a.items() if "tide" not in k} == {
            k: v for k, v in b.items() if "tide" not in k
        }


def test_tide_times(call, upstream):
    body = call("tide_times", spot_id="paekakariki", days=2)
    times = [datetime.fromisoformat(r["time"]) for r in body["rows"]]
    assert {t.date().isoformat() for t in times} == {"2026-12-22", "2026-12-23"}
    assert {t.utcoffset() for t in times} == {timedelta(hours=13)}
    assert {"spot", "generated_at", "model_run", "source", "datum"} <= body.keys()
    calls = upstream.tide_calls
    call("surf_forecast", spot_id="paekakariki", days=7)
    assert upstream.tide_calls == calls


def test_tide_times_explains_failure(call, upstream):
    upstream.tide_failure = httpx.Response(400, text="bad point")
    assert "bad point" in call("tide_times", spot_id="paekakariki")


def test_list_spots_shows_best_tide(call):
    best = {r["spot"]: r["best_tide"] for r in call("list_spots")["rows"]}
    assert best["lyall-bay"] == ["low"]
    assert best["paekakariki"] == ["low", "mid", "high"]


SEEN = {"spot_id": "paekakariki", "time": "2026-12-22T18:00", "surf_height_m": 0.6}


def test_observations_store_the_tide(call):
    saved = call("log_observation", **SEEN)
    assert saved["observation"]["tide_stage"] in {"low", "mid", "high"}
    (listed,) = call("list_observations")["rows"]
    assert listed["tide_height_m"] == saved["observation"]["tide_height_m"]


def test_observations_are_saved_without_tides(call, upstream):
    upstream.tide_failure = httpx.Response(500)
    saved = call("log_observation", **SEEN)
    assert saved["observation"]["tide_stage"] is None
    assert "tide unavailable" in saved["tide_note"]
    assert len(call("list_observations")["rows"]) == 1


OLD_FORECASTS = (
    "spot, time, marine_model, marine_run, weather_model, weather_run, logged_at, "
    "swell_height_m, swell_period_s, swell_direction_deg, surf_height_m, wind_wave_height_m, "
    "combined_height_m, wind_speed_kmh, wind_gust_kmh, wind_direction_deg, wind_class, "
    "precip_probability_pct, weather_code, verdicts"
)
OLD_OBSERVATIONS = (
    "spot, time, surf_height_m, wind_class, profile, verdict, surfed, notes, logged_at"
)


def test_older_databases_still_load(call, upstream, path):
    at = "2026-12-22T10:00:00+13:00"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            f"CREATE TABLE forecasts ({OLD_FORECASTS}, PRIMARY KEY "
            "(spot, time, marine_model, marine_run, weather_model, weather_run))"
        )
        db.execute(f"CREATE TABLE observations ({OLD_OBSERVATIONS}, PRIMARY KEY (spot, time))")
        run = "2026-12-21T00:00:00+13:00"
        old = ("paekakariki", at, "meteofrance_wave", run, "ecmwf_ifs", run, run)
        values = (0.5, 9, 270, 0.5, 0, 0.5, 5, 9, 90, "offshore", 0, 1, '{"beginners": "good"}')
        db.execute(f"INSERT INTO forecasts VALUES ({', '.join('?' * 20)})", old + values)
        db.execute(
            "INSERT INTO observations VALUES (?, ?, 0.6, NULL, 'beginners', 'good', 1, 'fun', ?)",
            ("paekakariki", at, at),
        )

    (row,) = call("list_observations")["rows"]
    assert (row["notes"], row["tide_stage"]) == ("fun", None)
    assert row["forecasts"][0]["verdict"] == "good"
    assert call("log_observation", **SEEN)["observation"]["tide_stage"]
    with closing(open_log(path)) as db:
        added, problems = asyncio.run(log_all(upstream.client(), [SPOT], PROFILES, db))
        assert added > 0
        assert problems == []
        stages = db.execute("SELECT count(tide_stage), count(*) FROM forecasts").fetchone()
    assert stages == (added, added + 1)
    with closing(open_observations(path)) as db:
        assert db.execute("SELECT count(*) FROM observations").fetchone()[0] == 2


def test_command_line_table_shows_tides(upstream):
    forecast = asyncio.run(upstream.client().forecast(SPOT))
    assert "not for navigation" in format_table(SPOT, forecast)
    upstream.tide_failure = httpx.Response(500)
    forecast = asyncio.run(upstream.client().forecast(SPOT))
    assert "tides unavailable" in format_table(SPOT, forecast)


def test_best_tide_must_be_a_known_stage(tmp_path):
    example = (CONFIG / "spots.example.yaml").read_text(encoding="utf-8")
    for bad in ("best_tide: []", "best_tide: [slack]"):
        path = tmp_path / "spots.yaml"
        path.write_text(example.replace("best_tide: [low]", bad), encoding="utf-8")
        with pytest.raises(ValueError, match="best_tide"):
            load_spots(path)
