"""High and low tides, and the tide at any time between them.

This module knows nothing about surfing, spots or where the data comes from, so
it can be reused elsewhere. A source of tides implements `TideProvider`.
"""

from bisect import bisect_right
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from itertools import pairwise
from math import cos, pi
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

from surf_mcp.runs import ModelRun

# Turning points closer together than this are ripples, not tides.
MIN_GAP = timedelta(hours=3)


class TideStage(StrEnum):
    LOW = "low"
    MID = "mid"
    HIGH = "high"


class TideDirection(StrEnum):
    RISING = "rising"
    FALLING = "falling"


class TideEvent(BaseModel):
    """A high or low tide."""

    model_config = ConfigDict(frozen=True)

    time: datetime
    kind: Literal["high", "low"]
    height_m: float


class Tide(BaseModel):
    """The tide at one moment. `fraction` is 0 at the adjacent low and 1 at the adjacent high."""

    height_m: float
    fraction: float
    stage: TideStage
    direction: TideDirection
    nearest: TideEvent


class TideTable(BaseModel):
    events: list[TideEvent]  # in time order, alternating between high and low
    datum: str
    source: str
    run: ModelRun


class TideError(RuntimeError):
    """Tides couldn't be found."""


class TideProvider(Protocol):
    async def tides(self, lat: float, lon: float, start: datetime, end: datetime) -> TideTable:
        """High and low tides from before `start` until after `end`, or TideError.

        Fetch at least 13 hours extra on each side, so that every moment between
        `start` and `end` has a tide before and after it.
        """
        ...


def stage_for(fraction: float) -> TideStage:
    if fraction < 1 / 3:
        return TideStage.LOW
    return TideStage.MID if fraction <= 2 / 3 else TideStage.HIGH


def tide_at(events: Sequence[TideEvent], when: datetime) -> Tide | None:
    """Tide at a time, on a cosine curve between the tides either side, or None outside them."""
    # Subtracting times in the same zone ignores daylight saving changes, so use UTC.
    when = when.astimezone(UTC)
    after = bisect_right(events, when, key=lambda e: e.time.astimezone(UTC))
    if after == 0:
        return None
    before = events[after - 1]
    elapsed = when - before.time.astimezone(UTC)
    if after == len(events):
        if elapsed:
            return None
        progress, following = 0.0, before
    else:
        following = events[after]
        progress = elapsed / (following.time.astimezone(UTC) - before.time.astimezone(UTC))
    curve = (1 - cos(pi * progress)) / 2
    fraction = curve if before.kind == "low" else 1 - curve
    return Tide(
        height_m=round(before.height_m + (following.height_m - before.height_m) * curve, 2),
        fraction=fraction,
        stage=stage_for(fraction),
        direction=TideDirection.RISING if before.kind == "low" else TideDirection.FALLING,
        nearest=before if progress <= 0.5 else following,
    )


def events_on_days(
    events: Sequence[TideEvent], tz: ZoneInfo, first_day: date, days: int
) -> list[TideEvent]:
    """Tides on `days` local calendar days, with local times."""
    last_day = first_day + timedelta(days=days - 1)
    local = [e.model_copy(update={"time": e.time.astimezone(tz)}) for e in events]
    return [e for e in local if first_day <= e.time.date() <= last_day]


def local_midnight(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time(), tz)


def find_events(heights: Sequence[tuple[datetime, float]]) -> list[TideEvent]:
    """High and low tides in evenly spaced heights.

    The real peak usually falls between two samples, so it is estimated from a
    parabola through the highest (or lowest) sample and its neighbours.
    """
    events: list[TideEvent] = []
    for (_, a), (at, b), (later, c) in zip(heights, heights[1:], heights[2:], strict=False):
        # One side allows a tie, so a flat top counts once.
        if a <= b > c:
            kind = "high"
        elif a >= b < c:
            kind = "low"
        else:
            continue
        if events and events[-1].kind == kind:
            continue  # a flat step on the way up or down, not a turn
        offset = (a - c) / (2 * (a - 2 * b + c))  # in samples, from -0.5 to 0.5
        events.append(
            TideEvent(
                time=(at + (later - at) * offset).replace(microsecond=0),
                kind=kind,
                height_m=round(b - (a - c) * offset / 4, 3),
            )
        )
    return _without_ripples(events)


def _without_ripples(events: list[TideEvent]) -> list[TideEvent]:
    """Remove pairs of turning points that are too close together, smallest change first."""
    while True:
        pairs = [
            (abs(b.height_m - a.height_m), i)
            for i, (a, b) in enumerate(pairwise(events))
            if b.time - a.time < MIN_GAP
        ]
        if not pairs:
            return events
        _, i = min(pairs)
        events = events[:i] + events[i + 2 :]
