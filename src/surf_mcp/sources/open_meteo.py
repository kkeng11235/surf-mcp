"""Open-Meteo marine and weather client.

Forecast responses don't say which model run they came from, so the run is read
from each model's metadata endpoint first. That only works for a named model,
which is why `best_match` is not supported.
"""

import asyncio
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from surf_mcp.models import Forecast, ForecastRow, GridCell, ModelRun, ModelRuns
from surf_mcp.scoring import classify_wind, surf_height
from surf_mcp.spots import Point, Spot

MAX_DAYS = 7
DEFAULT_MARINE_MODEL = "meteofrance_wave"
DEFAULT_WEATHER_MODEL = "ecmwf_ifs"

# Upstream advises waiting this long after a run is published before assuming
# that every server has it.
SETTLE_TIME = timedelta(minutes=10)
METADATA_TTL = timedelta(minutes=5)
ATTEMPTS = 3


class UpstreamError(RuntimeError):
    """Open-Meteo failed or returned something unusable."""


@dataclass(frozen=True)
class Endpoint:
    host: str
    path: str
    models: dict[str, str]  # model id -> name used in the attribution
    fields: dict[str, str]  # upstream variable -> ForecastRow field
    required: str  # variable that must have data somewhere in the response


MARINE = Endpoint(
    host="https://marine-api.open-meteo.com",
    path="/v1/marine",
    models={
        "meteofrance_wave": "MeteoFrance MFWAM",
        "ncep_gfswave025": "NCEP GFS Wave",
    },
    fields={
        "swell_wave_height": "swell_height_m",
        "swell_wave_period": "swell_period_s",
        "swell_wave_direction": "swell_direction_deg",
        "wind_wave_height": "wind_wave_height_m",
        "wave_height": "combined_height_m",
    },
    required="swell_wave_height",
)
WEATHER = Endpoint(
    host="https://api.open-meteo.com",
    path="/v1/forecast",
    models={"ecmwf_ifs": "ECMWF IFS", "ecmwf_ifs025": "ECMWF IFS 0.25°"},
    fields={
        "wind_speed_10m": "wind_speed_kmh",
        "wind_gusts_10m": "wind_gust_kmh",
        "wind_direction_10m": "wind_direction_deg",
        "precipitation_probability": "precip_probability_pct",
        "weather_code": "weather_code",
        "is_day": "is_daylight",
    },
    required="wind_speed_10m",
)


@dataclass(frozen=True)
class _Run:
    initialised_at: datetime
    available_at: datetime


@dataclass(frozen=True)
class _Series:
    run: ModelRun
    start: date
    values: dict[datetime, dict[str, Any]]  # UTC time -> ForecastRow fields


def _utc_now() -> datetime:
    return datetime.now(UTC)


def attribution(
    marine_model: str = DEFAULT_MARINE_MODEL, weather_model: str = DEFAULT_WEATHER_MODEL
) -> str:
    return (
        f"Open-Meteo.com ({MARINE.models[marine_model]}, "
        f"{WEATHER.models[weather_model]}), CC BY 4.0"
    )


class OpenMeteo:
    """Fetches forecasts, caching each model and point until a new run or a new local day."""

    def __init__(self, http: httpx.AsyncClient, now: Callable[[], datetime] = _utc_now) -> None:
        self._http = http
        self.now = now
        self._runs: dict[tuple[str, str], tuple[datetime, _Run]] = {}
        self._series: dict[tuple[str, str, float, float, str], _Series] = {}
        # One lock per cache key, so simultaneous requests share one upstream call.
        self._locks: defaultdict[tuple, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def forecast(
        self,
        spot: Spot,
        days: int = 3,
        step_hours: int = 3,
        marine_model: str = DEFAULT_MARINE_MODEL,
        weather_model: str = DEFAULT_WEATHER_MODEL,
        include_past: bool = False,
    ) -> Forecast:
        """Forecast for `days` local calendar days, starting from the current step today.

        `include_past` starts from midnight instead.
        """
        if not 1 <= days <= MAX_DAYS:
            raise ValueError(f"days must be between 1 and {MAX_DAYS}")
        if not 1 <= step_hours <= 24:
            raise ValueError("step_hours must be between 1 and 24")

        marine, weather = await asyncio.gather(
            self._get_series(MARINE, marine_model, spot.model_point, spot.timezone),
            self._get_series(WEATHER, weather_model, spot.location, spot.timezone),
        )
        tz = ZoneInfo(spot.timezone)
        now = self.now()
        last_day = now.astimezone(tz).date() + timedelta(days=days - 1)
        rows = []
        for time in sorted(marine.values.keys() & weather.values.keys()):
            local = time.astimezone(tz)
            is_past = not include_past and time <= now - timedelta(hours=step_hours)
            if is_past or local.date() > last_day or local.hour % step_hours:
                continue
            swell, wind = marine.values[time], weather.values[time]
            rain = _max_until_next_row(weather.values, time, step_hours)
            rows.append(
                ForecastRow(
                    time=local,
                    surf_height_m=surf_height(
                        spot, swell["swell_height_m"], swell["swell_direction_deg"]
                    ),
                    wind_class=classify_wind(
                        wind["wind_speed_kmh"], wind["wind_direction_deg"], spot.facing_deg
                    ),
                    **swell,
                    **(wind | {"precip_probability_pct": rain}),
                )
            )

        return Forecast(
            spot=spot.id,
            generated_at=now.astimezone(tz),
            model_run=ModelRuns(
                marine=_localise(marine.run, tz), weather=_localise(weather.run, tz)
            ),
            source=attribution(marine_model, weather_model),
            rows=rows,
        )

    async def _get_series(
        self, endpoint: Endpoint, model: str, point: Point, timezone: str
    ) -> _Series:
        if model not in endpoint.models:
            raise ValueError(f"unknown model {model!r}; choose from {', '.join(endpoint.models)}")
        key = (endpoint.path, model, point.lat, point.lon, timezone)
        async with self._locks[key]:
            return await self._load_series(endpoint, model, point, timezone, key)

    async def _load_series(
        self, endpoint: Endpoint, model: str, point: Point, timezone: str, key: tuple
    ) -> _Series:
        # The run must be read before the data. The other way round, a run
        # published in between would label old data as new.
        run = await self._get_run(endpoint, model)
        start = self.now().astimezone(ZoneInfo(timezone)).date()
        cached = self._series.get(key)
        if cached and cached.start == start and cached.run.initialised_at == run.initialised_at:
            return cached

        data = await self._get_json(
            endpoint.host + endpoint.path,
            {
                "latitude": point.lat,
                "longitude": point.lon,
                "models": model,
                "hourly": ",".join(endpoint.fields),
                "timezone": timezone,
                "timeformat": "unixtime",
                "start_date": start.isoformat(),
                "end_date": (start + timedelta(days=MAX_DAYS - 1)).isoformat(),
            },
        )
        fetched_at = self.now()
        settling = fetched_at < run.available_at + SETTLE_TIME
        try:
            series = _Series(
                run=ModelRun(
                    model=model,
                    initialised_at=run.initialised_at,
                    available_at=run.available_at,
                    fetched_at=fetched_at,
                    settling=settling,
                    grid_cell=GridCell(lat=data["latitude"], lon=data["longitude"]),
                ),
                start=start,
                values=_parse_hourly(endpoint, data["hourly"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise UpstreamError(f"unexpected {model} response from Open-Meteo") from exc
        if all(row[endpoint.fields[endpoint.required]] is None for row in series.values.values()):
            raise UpstreamError(
                f"{model} has no {endpoint.required} at {point.lat}, {point.lon}; "
                "the grid cell may be on land"
            )
        if not settling:
            self._series[key] = series
        return series

    async def _get_run(self, endpoint: Endpoint, model: str) -> _Run:
        key = (endpoint.host, model)
        async with self._locks[key]:
            return await self._load_run(endpoint, model, key)

    async def _load_run(self, endpoint: Endpoint, model: str, key: tuple) -> _Run:
        cached = self._runs.get(key)
        if cached and self.now() < cached[0] + METADATA_TTL:
            return cached[1]
        data = await self._get_json(f"{endpoint.host}/data/{model}/static/meta.json")
        try:
            run = _Run(
                initialised_at=datetime.fromtimestamp(data["last_run_initialisation_time"], UTC),
                available_at=datetime.fromtimestamp(data["last_run_availability_time"], UTC),
            )
        except (KeyError, TypeError) as exc:
            raise UpstreamError(f"no model run time in {model} metadata") from exc
        self._runs[key] = (self.now(), run)
        return run

    async def _get_json(self, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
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
            if response.status_code < 500:
                break
        raise UpstreamError(f"{url} failed: {error}")


def _parse_hourly(endpoint: Endpoint, hourly: dict[str, list[Any]]) -> dict[datetime, dict]:
    times = [datetime.fromtimestamp(t, UTC) for t in hourly["time"]]
    columns = [hourly[name] for name in endpoint.fields]
    names = list(endpoint.fields.values())
    return {
        time: dict(zip(names, row, strict=True)) for time, *row in zip(times, *columns, strict=True)
    }


def _max_until_next_row(
    values: dict[datetime, dict], time: datetime, step_hours: int
) -> float | None:
    """Highest hourly rain chance from this row to the next, so steps can't hide rain."""
    hours = (time + timedelta(hours=h) for h in range(step_hours + 1))
    chances = [values[hour]["precip_probability_pct"] for hour in hours if hour in values]
    return max((c for c in chances if c is not None), default=None)


def _localise(run: ModelRun, tz: ZoneInfo) -> ModelRun:
    return run.model_copy(
        update={
            name: getattr(run, name).astimezone(tz)
            for name in ("initialised_at", "available_at", "fetched_at")
        }
    )
