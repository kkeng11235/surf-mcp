"""Find and rank surfable sessions. The rules are in docs/design.md under "Sessions"."""

import asyncio
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from surf_mcp.models import (
    BestSessions,
    Forecast,
    Range,
    ScoredRow,
    Session,
    SpotOutlook,
    Verdict,
    Window,
)
from surf_mcp.profiles import Profile
from surf_mcp.scoring import active_advisories, score_forecast
from surf_mcp.sources.open_meteo import OpenMeteo, UpstreamError, attribution
from surf_mcp.spots import Spot

RANKED_VERDICTS = (Verdict.GOOD, Verdict.OK, Verdict.MARGINAL)
DAWN_HOURS = 3
HOUR = timedelta(hours=1)


def rows_in_window(rows: Sequence[ScoredRow], window: Window, now: datetime) -> list[ScoredRow]:
    """Remaining daylight rows in a window. Needs whole days of hourly rows to find dawn."""
    days = defaultdict(list)
    for row in rows:
        if row.is_daylight:
            days[row.time.date()].append(row)
    selected = []
    for daylight in days.values():
        if window == "dawn":
            daylight = daylight[:DAWN_HOURS]
        elif window == "am":
            daylight = [r for r in daylight if r.time.hour < 12]
        elif window == "pm":
            daylight = [r for r in daylight if r.time.hour >= 12]
        selected += [r for r in daylight if r.time + HOUR > now]
    return selected


def find_sessions(spot: Spot, rows: Sequence[ScoredRow]) -> list[Session]:
    """Join consecutive hours that share a surfable verdict."""
    groups: list[list[ScoredRow]] = []
    for row in rows:
        if row.verdict not in RANKED_VERDICTS:
            continue
        previous = groups[-1][-1] if groups else None
        if previous and previous.verdict == row.verdict and row.time - previous.time == HOUR:
            groups[-1].append(row)
        else:
            groups.append([row])
    return [_session(spot, group) for group in groups]


def _session(spot: Spot, rows: list[ScoredRow]) -> Session:
    # Rows with a surfable verdict always have swell and wind data.
    heights = [r.surf_height_m for r in rows]
    periods = [r.swell_period_s for r in rows]
    return Session(
        spot=spot.id,
        name=spot.name,
        start=rows[0].time,
        end=rows[-1].time + HOUR,
        verdict=rows[0].verdict,
        reason=_reason(rows),
        surf_height_m=Range(min=min(heights), max=max(heights)),
        swell_period_s=Range(min=min(periods), max=max(periods)),
        wind_classes=list(dict.fromkeys(r.wind_class for r in rows)),
        wind_speed_max_kmh=max(r.wind_speed_kmh for r in rows),
        wind_gust_max_kmh=max((r.wind_gust_kmh for r in rows if r.wind_gust_kmh), default=None),
        precip_probability_max_pct=max(
            (r.precip_probability_pct for r in rows if r.precip_probability_pct is not None),
            default=None,
        ),
        tide_stages=list(dict.fromkeys(r.tide_stage for r in rows if r.tide_stage)),
    )


def _reason(rows: list[ScoredRow]) -> str:
    """Why the session got its verdict, and how conditions change if it lasts over an hour."""
    if len(rows) == 1:
        return rows[0].reason
    speeds = [r.wind_speed_kmh for r in rows]
    parts = [
        f"{_span([r.surf_height_m for r in rows], 1)} m",
        f"wind {_span(speeds)} km/h",
    ]
    gusts = [r for r in rows if r.wind_gust_kmh is not None]
    if gusts:
        strongest = max(gusts, key=lambda r: r.wind_gust_kmh)
        parts.append(
            f"gusts {_span([r.wind_gust_kmh for r in gusts])} km/h "
            f"(strongest at {strongest.time:%H:%M})"
        )
    return f"At {rows[0].time:%H:%M}: {rows[0].reason}. Whole session: {', '.join(parts)}"


def _span(values: list[float], digits: int = 0) -> str:
    low, high = f"{min(values):.{digits}f}", f"{max(values):.{digits}f}"
    return low if low == high else f"{low} to {high}"


def rank(sessions: Sequence[Session]) -> list[Session]:
    """Best verdict first, then sooner days (more certain), longer sessions, earlier starts."""
    return sorted(
        sessions,
        key=lambda s: (
            RANKED_VERDICTS.index(s.verdict),
            s.start.date(),
            s.start - s.end,
            s.start,
            s.spot,
        ),
    )


async def best_sessions(
    client: OpenMeteo,
    spots: Sequence[Spot],
    profile_id: str,
    profile: Profile,
    days: int,
    window: Window,
    limit: int,
) -> BestSessions:
    """Rank sessions across spots. One spot failing doesn't hide the others."""
    results = await asyncio.gather(
        *(_spot_sessions(client, spot, profile_id, profile, days, window) for spot in spots)
    )
    outlooks = [outlook for outlook, _, _ in results]
    if all(outlook.status == "error" for outlook in outlooks):
        raise UpstreamError("; ".join(f"{o.spot}: {o.detail}" for o in outlooks))
    ranked = rank([session for _, _, sessions in results for session in sessions])
    return BestSessions(
        spot=[spot.id for spot in spots],
        generated_at=client.now(),
        profile=profile_id,
        window=window,
        model_run={o.spot: forecast.model_run for o, forecast, _ in results if forecast},
        source=attribution(),
        tide_source=next((f.tide.source for _, f, _ in results if f and f.tide.source), None),
        total_sessions=len(ranked),
        rows=ranked[:limit],
        spots=outlooks,
    )


async def _spot_sessions(
    client: OpenMeteo, spot: Spot, profile_id: str, profile: Profile, days: int, window: Window
) -> tuple[SpotOutlook, Forecast | None, list[Session]]:
    closure = _closed_throughout(spot, client.now(), days)
    if closure:
        outlook = SpotOutlook(spot=spot.id, name=spot.name, status="closed", detail=closure)
        return outlook, None, []
    try:
        forecast = await client.forecast(spot, days=days, step_hours=1, include_past=True)
    except UpstreamError as exc:
        outlook = SpotOutlook(spot=spot.id, name=spot.name, status="error", detail=str(exc))
        return outlook, None, []
    scored = score_forecast(spot, profile_id, profile, forecast)
    rows = rows_in_window(scored.rows, window, forecast.generated_at)
    outlook = SpotOutlook(
        spot=spot.id,
        name=spot.name,
        status="ok",
        tide_note=forecast.tide.note,
        verdict_hours=Counter(row.verdict for row in rows),
    )
    return outlook, forecast, find_sessions(spot, rows)


def _closed_throughout(spot: Spot, now: datetime, days: int) -> str | None:
    """Reason for a closure covering every requested day, so no forecast is needed."""
    today = now.astimezone(ZoneInfo(spot.timezone)).date()
    reasons = []
    for offset in range(days):
        closures = [
            a.reason
            for a in active_advisories(spot, today + timedelta(days=offset))
            if a.effect == "closed"
        ]
        if not closures:
            return None
        reasons += closures
    return "; ".join(dict.fromkeys(reasons))
