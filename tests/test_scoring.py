from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from surf_mcp.models import ForecastRow, Verdict, WindClass
from surf_mcp.profiles import Profile, load_profiles
from surf_mcp.scoring import classify_wind, in_swell_window, score, surf_height
from surf_mcp.spots import Advisory, load_spots

CONFIG = Path(__file__).parent.parent / "config"
SPOT = load_spots(CONFIG / "spots.example.yaml")["paekakariki"]  # faces 270, window 200-320
PROFILES = load_profiles(CONFIG / "profiles.example.yaml")
LONGBOARD = PROFILES["intermediate_longboard"]
BEGINNERS = PROFILES["beginners"]


def row(**changes) -> ForecastRow:
    values = {
        "time": datetime(2026, 12, 23, 9, tzinfo=timezone(timedelta(hours=13))),
        "swell_height_m": 1.5,
        "swell_period_s": 10,
        "swell_direction_deg": 270,
        "surf_height_m": 1.5,
        "wind_wave_height_m": 0.1,
        "combined_height_m": 1.6,
        "wind_speed_kmh": 10,
        "wind_gust_kmh": 20,
        "wind_direction_deg": 90,
        "wind_class": WindClass.OFFSHORE,
        "precip_probability_pct": 0,
        "weather_code": 1,
        "is_daylight": True,
    }
    return ForecastRow(**(values | changes))


@pytest.mark.parametrize(
    ("direction", "expected"),
    [
        (90, WindClass.OFFSHORE),
        (135, WindClass.OFFSHORE),
        (45, WindClass.OFFSHORE),
        (136, WindClass.CROSS_OFFSHORE),
        (170, WindClass.CROSS_OFFSHORE),
        (171, WindClass.CROSS),
        (190, WindClass.CROSS),
        (350, WindClass.CROSS),
        (191, WindClass.CROSS_ONSHORE),
        (225, WindClass.CROSS_ONSHORE),
        (226, WindClass.ONSHORE),
        (270, WindClass.ONSHORE),
    ],
)
def test_wind_class_boundaries(direction, expected):
    assert classify_wind(10, direction, facing_deg=270) is expected


def test_wind_class_across_north():
    assert classify_wind(10, 350, facing_deg=180) is WindClass.OFFSHORE
    assert classify_wind(10, 10, facing_deg=180) is WindClass.OFFSHORE


def test_light_wind_is_glassy_and_missing_wind_is_unknown():
    assert classify_wind(4.9, 270, 270) is WindClass.GLASSY
    assert classify_wind(5, 270, 270) is WindClass.ONSHORE
    assert classify_wind(None, 270, 270) is None
    assert classify_wind(10, None, 270) is None


@pytest.mark.parametrize(
    ("direction", "window", "expected"),
    [
        (200, (200, 320), True),
        (320, (200, 320), True),
        (199, (200, 320), False),
        (350, (300, 60), True),
        (60, (300, 60), True),
        (180, (300, 60), False),
        (123, (0, 360), True),
    ],
)
def test_swell_window(direction, window, expected):
    assert in_swell_window(direction, window) is expected


def test_surf_height_uses_spot_factors():
    spot = SPOT.model_copy(update={"size_factor": 0.8, "out_of_window_factor": 0.5})
    assert surf_height(spot, 2.0, 270) == 1.6
    assert surf_height(spot, 2.0, 90) == 0.8
    assert surf_height(spot, None, 270) is None


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, Verdict.GOOD),
        ({"surf_height_m": 1.0}, Verdict.GOOD),
        ({"surf_height_m": 1.8}, Verdict.GOOD),
        ({"surf_height_m": 1.9}, Verdict.OK),
        ({"surf_height_m": 2.0}, Verdict.OK),
        ({"surf_height_m": 2.01}, Verdict.TOO_BIG),
        ({"surf_height_m": 0.99}, Verdict.SKIP),
        ({"swell_period_s": 6.9}, Verdict.SKIP),
        ({"wind_speed_kmh": 28}, Verdict.GOOD),
        ({"wind_speed_kmh": 28.1}, Verdict.BLOWN_OUT),
        ({"wind_speed_kmh": 15, "wind_class": WindClass.CROSS}, Verdict.GOOD),
        ({"wind_speed_kmh": 16, "wind_class": WindClass.CROSS}, Verdict.BLOWN_OUT),
        ({"wind_gust_kmh": 45}, Verdict.GOOD),
        ({"wind_gust_kmh": 46}, Verdict.BLOWN_OUT),
        ({"wind_gust_kmh": None}, Verdict.NO_DATA),
        # Worth a look: small, long-period, light offshore
        ({"surf_height_m": 0.9, "swell_period_s": 12}, Verdict.MARGINAL),
        ({"surf_height_m": 0.9, "swell_period_s": 12, "wind_speed_kmh": 16}, Verdict.SKIP),
        (
            {"surf_height_m": 0.9, "swell_period_s": 12, "wind_class": WindClass.ONSHORE},
            Verdict.SKIP,
        ),
        # Meets the normal rules too, so it is not demoted to worth a look
        ({"surf_height_m": 1.0, "swell_period_s": 12}, Verdict.GOOD),
        # Order: size before wind, wind before too small
        ({"surf_height_m": 3, "wind_speed_kmh": 60}, Verdict.TOO_BIG),
        ({"surf_height_m": 0.2, "wind_speed_kmh": 60}, Verdict.BLOWN_OUT),
        ({"surf_height_m": None}, Verdict.NO_DATA),
        ({"wind_class": None}, Verdict.NO_DATA),
        ({"precip_probability_pct": 100}, Verdict.GOOD),  # profile has no rain limit
    ],
)
def test_longboard_verdicts(changes, expected):
    assert score(SPOT, LONGBOARD, row(**changes))[0] is expected


@pytest.mark.parametrize(
    ("rain", "expected"),
    [(30, Verdict.GOOD), (31, Verdict.MARGINAL), (None, Verdict.MARGINAL)],
)
def test_beginner_rain_limit(rain, expected):
    verdict, reason = score(SPOT, BEGINNERS, row(surf_height_m=0.5, precip_probability_pct=rain))
    assert verdict is expected
    assert "weather warnings not checked" in reason


@pytest.mark.parametrize(
    ("until", "effect", "expected"),
    [
        (None, "closed", Verdict.CLOSED),
        (date(2026, 12, 23), "closed", Verdict.CLOSED),
        (date(2026, 12, 22), "closed", Verdict.GOOD),
        (None, "caution", Verdict.GOOD),
    ],
)
def test_advisories(until, effect, expected):
    advisory = Advisory(
        **{"reason": "sharks", "from": date(2026, 12, 15), "until": until, "effect": effect}
    )
    spot = SPOT.model_copy(update={"advisories": [advisory]})
    verdict, reason = score(spot, LONGBOARD, row())
    assert verdict is expected
    assert ("sharks" in reason) == (until != date(2026, 12, 22))


def test_future_advisory_is_ignored():
    advisory = Advisory(**{"reason": "x", "from": date(2026, 12, 24), "effect": "closed"})
    spot = SPOT.model_copy(update={"advisories": [advisory]})
    assert score(spot, LONGBOARD, row())[0] is Verdict.GOOD


def test_gust_limit_is_optional():
    data = LONGBOARD.model_dump()
    del data["wind_kmh"]["gust_max"]
    profile = Profile.model_validate(data)
    assert score(SPOT, profile, row(wind_gust_kmh=90))[0] is Verdict.GOOD
    assert score(SPOT, profile, row(wind_gust_kmh=None))[0] is Verdict.GOOD


def test_profile_limits_must_be_ordered():
    data = LONGBOARD.model_dump()
    data["height_m"]["hard_max"] = 0.5
    with pytest.raises(ValueError, match="min <= ideal_max <= hard_max"):
        Profile.model_validate(data)
