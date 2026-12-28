"""Requests to Open-Meteo that the forecast and tide sources share."""

import asyncio
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

# Upstream advises waiting this long after a run is published before assuming
# that every server has it.
SETTLE_TIME = timedelta(minutes=10)
METADATA_TTL = timedelta(minutes=5)
ATTEMPTS = 3
DEFAULT_RETRY_AFTER_SECONDS = 60


class UpstreamError(RuntimeError):
    """Open-Meteo failed or returned something unusable."""


class RateLimitedError(UpstreamError):
    def __init__(self, message: str, retry_after: timedelta) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True)
class Run:
    initialised_at: datetime
    available_at: datetime

    def settling_at(self, time: datetime) -> bool:
        return time < self.available_at + SETTLE_TIME


def utc_now() -> datetime:
    return datetime.now(UTC)


class OpenMeteoApi:
    def __init__(self, http: httpx.AsyncClient, now: Callable[[], datetime] = utc_now) -> None:
        self._http = http
        self.now = now
        self._runs: dict[tuple[str, str], tuple[datetime, Run]] = {}
        self._locks: defaultdict[tuple, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def get_run(self, host: str, model: str) -> Run:
        """The model's latest run, checked at most every few minutes."""
        key = (host, model)
        async with self._locks[key]:
            cached = self._runs.get(key)
            if cached and self.now() < cached[0] + METADATA_TTL:
                return cached[1]
            data = await self.get_json(f"{host}/data/{model}/static/meta.json")
            try:
                run = Run(
                    initialised_at=datetime.fromtimestamp(
                        data["last_run_initialisation_time"], UTC
                    ),
                    available_at=datetime.fromtimestamp(data["last_run_availability_time"], UTC),
                )
            except (KeyError, TypeError) as exc:
                raise UpstreamError(f"no model run time in {model} metadata") from exc
            self._runs[key] = (self.now(), run)
            return run

    async def get_json(self, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """GET with retries for network errors and 5xx. Other errors, 429 included, fail at once."""
        error = ""
        for attempt in range(ATTEMPTS):
            if attempt:
                await asyncio.sleep(0.5 * attempt)
            try:
                response = await self._http.get(url, params=params)
            except httpx.TransportError as exc:
                error = type(exc).__name__
                continue
            if response.is_success:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise UpstreamError(f"{url} did not return JSON") from exc
                if not isinstance(data, dict):
                    raise UpstreamError(f"{url} did not return a JSON object")
                return data
            error = f"HTTP {response.status_code}: {response.text[:200]}"
            if response.status_code == 429:
                raise RateLimitedError(f"{url} failed: {error}", _retry_after(response))
            if response.status_code < 500:
                break
        raise UpstreamError(f"{url} failed: {error}")


def _retry_after(response: httpx.Response) -> timedelta:
    value = response.headers.get("retry-after", "")
    return timedelta(seconds=int(value) if value.isdecimal() else DEFAULT_RETRY_AFTER_SECONDS)
