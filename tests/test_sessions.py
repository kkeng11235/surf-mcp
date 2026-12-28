import asyncio
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from surf_mcp.models import ScoredRow, Verdict, WindClass
from surf_mcp.profiles import load_profiles
from surf_mcp.sessions import best_sessions, find_sessions, rank, rows_in_window
from surf_mcp.sources.open_meteo import UpstreamError
from surf_mcp.spots import Advisory, load_spots

CONFIG = Path(__file__).parent.parent / "config"
SPOTS = load_spots(CONFIG / "spots.example.yaml")
SPOT = SPOTS["paekakariki"]
BEGINNERS = load_profiles(CONFIG / "profiles.example.yaml")["beginners"]
TZ = ZoneInfo("Pacific/Auckland")
MIDNIGHT = datetime(2026, 12, 23, tzinfo=TZ)


def day(verdicts: dict[int, Verdict], start: datetime = MIDNIGHT) -> list[ScoredRow]:
    """24 hourly rows, light from 06:00 to 20:59, skip unless given a verdict."""
    return [
        ScoredRow(
            time=start + timedelta(hours=hour),
            swell_height_m=1,
            swell_period_s=8 + hour / 10,
            swell_direction_deg=270,
            surf_height_m=hour / 10,
            wind_wave_height_m=0,
            combined_height_m=1,
            wind_speed_kmh=hour,
            wind_gust_kmh=hour * 2,
            wind_direction_deg=90,
            wind_class=WindClass.OFFSHORE,
            precip_probability_pct=hour,
            weather_code=0,
            is_daylight=6 <= hour <= 20,
            verdict=verdicts.get(hour, Verdict.SKIP),
            reason=f"hour {hour}",
        )
        for hour in range(24)
    ]


def hours(rows) -> list[int]:
    return [row.time.hour for row in rows]


@pytest.mark.parametrize(
    ("window", "expected"),
    [
        ("dawn", [6, 7, 8]),
        ("am", [6, 7, 8, 9, 10, 11]),
        ("pm", list(range(12, 21))),
        ("any", list(range(6, 21))),
    ],
)
def test_windows_only_include_daylight(window, expected):
    assert hours(rows_in_window(day({}), window, MIDNIGHT)) == expected


def test_past_hours_are_dropped_without_moving_dawn():
    now = MIDNIGHT + timedelta(hours=7, minutes=30)
    assert hours(rows_in_window(day({}), "dawn", now)) == [7, 8]
    assert rows_in_window(day({}), "dawn", MIDNIGHT + timedelta(hours=14)) == []


def test_sessions_join_consecutive_hours_with_the_same_verdict():
    good, ok = Verdict.GOOD, Verdict.OK
    rows = day({7: good, 8: good, 9: ok, 12: ok, 13: Verdict.TOO_BIG})
    found = find_sessions(SPOT, rows)
    assert [(s.start.hour, s.end.hour, s.verdict) for s in found] == [
        (7, 9, good),
        (9, 10, ok),
        (12, 13, ok),
    ]
    first = found[0]
    assert (first.surf_height_m.min, first.surf_height_m.max) == (0.7, 0.8)
    assert (first.wind_speed_max_kmh, first.wind_gust_max_kmh) == (8, 16)
    assert first.precip_probability_max_pct == 8
    assert first.reason == (
        "At 07:00: hour 7. Whole session: 0.7 to 0.8 m, wind 7 to 8 km/h, "
        "gusts 14 to 16 km/h (strongest at 08:00)"
    )
    assert found[1].reason == "hour 9"  # one hour, so there is nothing to add


def test_reason_shows_wind_that_builds_after_a_calm_start():
    rows = day({h: Verdict.GOOD for h in range(7, 13)})
    gusts = {7: 6, 8: 9, 9: 15, 10: 24, 11: 35, 12: 43}
    rows = [r.model_copy(update={"wind_gust_kmh": gusts.get(r.time.hour)}) for r in rows]
    (session,) = find_sessions(SPOT, rows)
    assert "gusts 6 to 43 km/h (strongest at 12:00)" in session.reason
    unknown = [r.model_copy(update={"wind_gust_kmh": None}) for r in rows]
    assert "gusts" not in find_sessions(SPOT, unknown)[0].reason


def test_ranking_order():
    good, ok = Verdict.GOOD, Verdict.OK
    today = find_sessions(SPOT, day({6: ok, 8: good, 10: good, 11: good}))
    tomorrow = find_sessions(
        SPOT, day({h: good for h in range(6, 12)}, MIDNIGHT + timedelta(days=1))
    )
    ranked = rank(tomorrow + today)
    assert [(s.start.day, s.start.hour, s.verdict) for s in ranked] == [
        (23, 10, good),
        (23, 8, good),
        (24, 6, good),
        (23, 6, ok),
    ]


def run(upstream, spots, days=7, limit=10):
    return asyncio.run(
        best_sessions(upstream.client(), spots, "beginners", BEGINNERS, days, "any", limit)
    )


def test_closed_spots_are_listed_but_not_fetched(upstream):
    result = run(upstream, [SPOTS["titahi-bay"]])
    assert result.spots[0].status == "closed"
    assert "shark" in result.spots[0].detail
    assert result.rows == []
    assert upstream.data_calls == 0


def test_closure_ending_midway_only_hides_its_own_days(upstream):
    advisory = Advisory(
        **{
            "reason": "x",
            "from": date(2026, 12, 1),
            "until": date(2026, 12, 24),
            "effect": "closed",
        }
    )
    result = run(upstream, [SPOT.model_copy(update={"advisories": [advisory]})])
    assert result.spots[0].status == "ok"
    assert result.spots[0].verdict_hours[Verdict.CLOSED] > 0
    assert all(s.start.date() > date(2026, 12, 24) for s in result.rows)


def test_one_failing_spot_does_not_hide_others(upstream):
    upstream.fail_latitude = SPOTS["lyall-bay"].model_point.lat
    result = run(upstream, [SPOT, SPOTS["lyall-bay"]])
    assert [s.status for s in result.spots] == ["ok", "error"]
    assert set(result.model_run) == {"paekakariki"}
    with pytest.raises(UpstreamError, match="lyall-bay"):
        run(upstream, [SPOTS["lyall-bay"]])


def test_limit_reports_the_total(upstream):
    everything = run(upstream, [SPOT], limit=50)
    limited = run(upstream, [SPOT], limit=1)
    assert everything.total_sessions == limited.total_sessions == len(everything.rows)
    assert limited.rows == everything.rows[:1]


def test_concurrent_requests_share_upstream_calls(upstream):
    client = upstream.client()

    async def twice():
        await asyncio.gather(client.forecast(SPOT), client.forecast(SPOT))

    asyncio.run(twice())
    assert upstream.data_calls == 2
    assert upstream.meta_calls == 2
