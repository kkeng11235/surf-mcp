"""Wind classes, surf height and verdicts. Pure functions; limits come from config.

The rules and their order are documented in docs/design.md under "Scoring".
"""

from datetime import date

from surf_mcp.models import (
    Forecast,
    ForecastRow,
    ScoredForecast,
    ScoredRow,
    Verdict,
    WindClass,
)
from surf_mcp.profiles import Profile
from surf_mcp.spots import ALL_STAGES, Advisory, Spot
from surf_mcp.tides import TideEvent, TideStage

GLASSY_BELOW_KMH = 5
# Largest angle from straight offshore for each class; anything wider is onshore.
WIND_CLASS_MAX_ANGLE = (
    (45, WindClass.OFFSHORE),
    (80, WindClass.CROSS_OFFSHORE),
    (100, WindClass.CROSS),
    (135, WindClass.CROSS_ONSHORE),
)
# A tide that doesn't suit the spot lowers a verdict one step, but never rules it out.
WRONG_TIDE = {Verdict.GOOD: Verdict.OK, Verdict.OK: Verdict.MARGINAL}
OFFSHORE_CLASSES = {WindClass.OFFSHORE, WindClass.CROSS_OFFSHORE}


def classify_wind(
    speed_kmh: float | None, direction_deg: float | None, facing_deg: float
) -> WindClass | None:
    """Classify wind by the angle between where it comes from and straight offshore."""
    if speed_kmh is None:
        return None
    if speed_kmh < GLASSY_BELOW_KMH:
        return WindClass.GLASSY
    if direction_deg is None:
        return None
    offshore = facing_deg + 180
    angle = abs((direction_deg - offshore + 180) % 360 - 180)
    for max_angle, wind_class in WIND_CLASS_MAX_ANGLE:
        if angle <= max_angle:
            return wind_class
    return WindClass.ONSHORE


def in_swell_window(direction_deg: float, window: tuple[float, float]) -> bool:
    """Whether a direction is in a window running clockwise from its first to second bound."""
    start, end = window
    if abs(end - start) == 360:
        return True
    return (direction_deg - start) % 360 <= (end - start) % 360


def surf_height(
    spot: Spot, swell_height_m: float | None, swell_direction_deg: float | None
) -> float | None:
    """Swell height corrected for the spot, and reduced when outside its swell window."""
    if swell_height_m is None or swell_direction_deg is None:
        return None
    height = swell_height_m * spot.size_factor
    if not in_swell_window(swell_direction_deg, spot.swell_window):
        height *= spot.out_of_window_factor
    return round(height, 2)


def active_advisories(spot: Spot, on: date) -> list[Advisory]:
    return [a for a in spot.advisories if a.from_ <= on and (a.until is None or on <= a.until)]


def score(spot: Spot, profile: Profile, row: ForecastRow) -> tuple[Verdict, str]:
    """Verdict and one-line reason for one forecast row."""
    advisories = active_advisories(spot, row.time.date())
    for advisory in advisories:
        if advisory.effect == "closed":
            return Verdict.CLOSED, advisory.reason

    verdict, reason = _score_conditions(profile, row)
    notes = [f"caution: {advisory.reason}" for advisory in advisories]
    if verdict in {Verdict.GOOD, Verdict.OK, Verdict.MARGINAL}:
        if row.tide_stage and row.tide_stage not in spot.best_tide:
            verdict = WRONG_TIDE.get(verdict, verdict)
        tide = _tide_reason(spot, row)
        if tide:
            notes.insert(0, tide)
        if profile.weather.no_warnings:
            notes.append("weather warnings not checked")
    return verdict, "; ".join([reason, *notes])


def _tide_reason(spot: Spot, row: ForecastRow) -> str:
    any_tide = set(spot.best_tide) == set(ALL_STAGES)
    if row.tide_stage is None:
        return "" if any_tide else "tide not checked"
    tide = f"{row.tide_stage} tide"
    if row.tide_stage is TideStage.MID:
        tide += f", {row.tide_direction}" if row.tide_direction else ""
    elif row.nearest_tide:
        tide += f" {_clock(row.nearest_tide)}"
    if any_tide:
        return tide
    if row.tide_stage in spot.best_tide:
        return f"{tide}, suits {spot.name}"
    return f"{tide}, but {spot.name} is better at {' or '.join(spot.best_tide)} tide"


def _clock(event: TideEvent) -> str:
    return f"{event.time.hour % 12 or 12}:{event.time:%M}{'am' if event.time.hour < 12 else 'pm'}"


def _score_conditions(profile: Profile, row: ForecastRow) -> tuple[Verdict, str]:
    height, period = row.surf_height_m, row.swell_period_s
    speed, wind_class = row.wind_speed_kmh, row.wind_class
    if height is None or period is None or speed is None or wind_class is None:
        return Verdict.NO_DATA, "swell or wind data missing"

    limits = profile.height_m
    size = f"{height:.1f} m at {period:.0f} s"
    wind = f"{wind_class.value.replace('_', '-')} {speed:.0f} km/h"
    if height > limits.hard_max:
        return Verdict.TOO_BIG, f"{height:.2f} m is over the {limits.hard_max:g} m limit"

    is_offshore = wind_class in OFFSHORE_CLASSES
    wind_max = profile.wind_kmh.offshore_max if is_offshore else profile.wind_kmh.any_direction_max
    if speed > wind_max:
        return Verdict.BLOWN_OUT, f"{wind} is over the {wind_max:g} km/h limit"
    gust, gust_max = row.wind_gust_kmh, profile.wind_kmh.gust_max
    if gust_max is not None:
        if gust is None:
            return Verdict.NO_DATA, "gust data missing"
        if gust > gust_max:
            return Verdict.BLOWN_OUT, f"{wind}, gusts {gust:.0f} km/h over the {gust_max:g} limit"

    if height < limits.min or period < profile.period_s.min:
        if _worth_a_look(profile, height, period, speed, wind_class):
            return Verdict.MARGINAL, f"small but clean: {size}, {wind}"
        if height < limits.min:
            return Verdict.SKIP, f"{height:.2f} m is under the {limits.min:g} m minimum"
        return (
            Verdict.SKIP,
            f"{period:.1f} s period is under the {profile.period_s.min:g} s minimum",
        )

    rain_max = profile.weather.rain_probability_max
    if rain_max is not None:
        rain = row.precip_probability_pct
        if rain is None:
            return Verdict.MARGINAL, f"{size}, {wind}, but rain chance is unknown"
        if rain > rain_max:
            return Verdict.MARGINAL, f"{size}, {wind}, but {rain:.0f}% chance of rain"

    if height > limits.ideal_max:
        return Verdict.OK, f"{size} is bigger than ideal, {wind}"
    return Verdict.GOOD, f"{size}, {wind}"


def _worth_a_look(
    profile: Profile, height: float, period: float, speed: float, wind_class: WindClass
) -> bool:
    rule = profile.worth_a_look
    return (
        rule is not None
        and rule.height_m.min <= height <= rule.height_m.max
        and period >= rule.period_s.min
        and wind_class in OFFSHORE_CLASSES | {WindClass.GLASSY}
        and speed <= profile.wind_kmh.any_direction_max
    )


def score_forecast(
    spot: Spot, profile_id: str, profile: Profile, forecast: Forecast
) -> ScoredForecast:
    rows = []
    for row in forecast.rows:
        verdict, reason = score(spot, profile, row)
        rows.append(ScoredRow(**row.model_dump(), verdict=verdict, reason=reason))
    return ScoredForecast(**forecast.model_dump(exclude={"rows"}), profile=profile_id, rows=rows)
