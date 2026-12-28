"""Tides from Open-Meteo's sea level forecast (MeteoFrance SMOC).

The model gives hourly sea level, from which the high and low tides are worked
out. It includes some weather effects as well as the tide, and is relative to
mean sea level, not chart datum. It is not suitable for navigation.
"""

import asyncio
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from surf_mcp.runs import GridCell, ModelRun
from surf_mcp.sources.open_meteo_api import (
    OpenMeteoApi,
    RateLimitedError,
    Run,
    UpstreamError,
    utc_now,
)
from surf_mcp.tides import TideError, TideTable, find_events

HOST = "https://marine-api.open-meteo.com"
MODEL = "meteofrance_currents"  # Open-Meteo's name for SMOC, which covers currents and tides
VARIABLE = "sea_level_height_msl"
DATUM = "mean sea level"
SOURCE = "Open-Meteo.com (MeteoFrance SMOC), CC BY 4.0"

# Extra time on each side, so there is a high or low tide before and after the period.
PADDING = timedelta(hours=13)
# Tides are an extra, so a slow response must not hold up the forecast for long.
TIMEOUT_SECONDS = 10


class OpenMeteoTides:
    """A `TideProvider` that caches each point and period until a new model run."""

    def __init__(self, http: httpx.AsyncClient, now: Callable[[], datetime] = utc_now) -> None:
        self._api = OpenMeteoApi(http, now)
        self._tables: dict[tuple[float, float, date, date], TideTable] = {}
        self._locks: defaultdict[tuple[float, float], asyncio.Lock] = defaultdict(asyncio.Lock)
        self._blocked_until = datetime.min.replace(tzinfo=UTC)

    async def tides(self, lat: float, lon: float, start: datetime, end: datetime) -> TideTable:
        first = (start - PADDING).astimezone(UTC).date()
        last = (end + PADDING).astimezone(UTC).date()
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS), self._locks[lat, lon]:
                return await self._load(lat, lon, first, last)
        except TimeoutError as exc:
            raise TideError("Open-Meteo took too long") from exc
        except RateLimitedError as exc:
            self._blocked_until = self._api.now() + exc.retry_after
            raise TideError("Open-Meteo's rate limit was reached") from exc
        except UpstreamError as exc:
            raise TideError(str(exc)) from exc

    async def _load(self, lat: float, lon: float, first: date, last: date) -> TideTable:
        if self._api.now() < self._blocked_until:
            raise TideError("waiting for Open-Meteo's rate limit to clear")
        run = await self._api.get_run(HOST, MODEL)
        key = (lat, lon, first, last)
        cached = self._tables.get(key)
        if cached and cached.run.initialised_at == run.initialised_at:
            return cached

        data = await self._api.get_json(
            f"{HOST}/v1/marine",
            {
                "latitude": lat,
                "longitude": lon,
                "models": MODEL,
                "hourly": VARIABLE,
                "timeformat": "unixtime",
                "start_date": first.isoformat(),
                "end_date": last.isoformat(),
            },
        )
        table = self._parse(data, run)
        if not table.run.settling:
            # Dropping tables from older runs stops the cache growing for ever.
            self._tables = {
                k: t for k, t in self._tables.items() if t.run.initialised_at == run.initialised_at
            }
            self._tables[key] = table
        return table

    def _parse(self, data: dict[str, Any], run: Run) -> TideTable:
        try:
            hourly = data["hourly"]
            samples = list(zip(hourly["time"], hourly[VARIABLE], strict=True))
            fetched_at = self._api.now()
            model_run = ModelRun(
                model=MODEL,
                initialised_at=run.initialised_at,
                available_at=run.available_at,
                fetched_at=fetched_at,
                settling=run.settling_at(fetched_at),
                grid_cell=GridCell(lat=data["latitude"], lon=data["longitude"]),
            )
            while samples and samples[-1][1] is None:  # past the end of the forecast
                samples.pop()
            if any(height is None for _, height in samples):
                raise TideError("sea level data has gaps")
            events = find_events([(datetime.fromtimestamp(t, UTC), h) for t, h in samples])
        except (KeyError, TypeError, ValueError) as exc:
            raise TideError("unexpected sea level response from Open-Meteo") from exc
        if not events:
            raise TideError("no sea level data here; the grid cell may be on land")
        return TideTable(events=events, datum=DATUM, source=SOURCE, run=model_run)
