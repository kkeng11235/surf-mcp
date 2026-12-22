import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from surf_mcp.cli import format_table
from surf_mcp.profiles import load_profiles
from surf_mcp.scoring import score_forecast
from surf_mcp.sources import open_meteo
from surf_mcp.sources.open_meteo import OpenMeteo, UpstreamError
from surf_mcp.spots import load_spots

ROOT = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
SPOT = load_spots(ROOT / "config/spots.example.yaml")["paekakariki"]
NOW = datetime(2026, 12, 22, 7, 0, tzinfo=UTC)  # 20:00 in Wellington


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


class Upstream:
    """Serves recorded responses and counts data requests."""

    def __init__(self) -> None:
        self.now = NOW
        self.data_calls = 0
        self.failures: list[httpx.Response | Exception] = []
        self.bodies = {n: fixture(n) for n in ("marine", "weather", "marine_meta", "weather_meta")}

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.failures:
            failure = self.failures.pop()
            if isinstance(failure, Exception):
                raise failure
            return failure
        kind = "marine" if request.url.host.startswith("marine") else "weather"
        if request.url.path.endswith("meta.json"):
            return httpx.Response(200, json=self.bodies[f"{kind}_meta"])
        self.data_calls += 1
        return httpx.Response(200, json=self.bodies[kind])

    def client(self) -> OpenMeteo:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handle))
        return OpenMeteo(http, now=lambda: self.now)


@pytest.fixture
def upstream(monkeypatch) -> Upstream:
    async def no_sleep(_):
        pass

    monkeypatch.setattr(open_meteo.asyncio, "sleep", no_sleep)
    return Upstream()


def get(client: OpenMeteo, **kwargs):
    return asyncio.run(client.forecast(SPOT, **kwargs))


def test_rows_are_local_stepped_and_joined(upstream):
    forecast = get(upstream.client(), days=2)
    assert [r.time.isoformat() for r in forecast.rows][:3] == [
        "2026-12-22T18:00:00+13:00",
        "2026-12-22T21:00:00+13:00",
        "2026-12-23T00:00:00+13:00",
    ]
    assert forecast.rows[-1].time.isoformat() == "2026-12-23T21:00:00+13:00"

    first = forecast.rows[0]
    marine, weather = upstream.bodies["marine"]["hourly"], upstream.bodies["weather"]["hourly"]
    i = marine["time"].index(int(first.time.timestamp()))
    j = weather["time"].index(int(first.time.timestamp()))
    assert first.swell_height_m == marine["swell_wave_height"][i]
    assert first.combined_height_m == marine["wave_height"][i]
    assert first.wind_speed_kmh == weather["wind_speed_10m"][j]
    assert first.wind_direction_deg == weather["wind_direction_10m"][j]


def test_reports_run_and_fetch_time(upstream):
    forecast = get(upstream.client())
    for run, meta in (
        (forecast.model_run.marine, upstream.bodies["marine_meta"]),
        (forecast.model_run.weather, upstream.bodies["weather_meta"]),
    ):
        assert run.initialised_at.timestamp() == meta["last_run_initialisation_time"]
        assert run.fetched_at == NOW
        assert not run.settling
    table = format_table(SPOT, forecast)
    assert forecast.model_run.marine.initialised_at.isoformat(timespec="minutes") in table


def test_caches_until_new_run(upstream):
    client = upstream.client()
    get(client, days=1)
    get(client, days=7)
    assert upstream.data_calls == 2  # one marine, one weather

    upstream.now += timedelta(minutes=6)
    get(client)
    assert upstream.data_calls == 2

    upstream.now += timedelta(hours=1)
    meta = upstream.bodies["marine_meta"]
    meta["last_run_initialisation_time"] += 43200
    meta["last_run_availability_time"] = int(upstream.now.timestamp()) - 3600
    get(client)
    assert upstream.data_calls == 3


def test_refetches_on_new_local_day(upstream):
    client = upstream.client()
    get(client)
    upstream.now += timedelta(hours=5)
    get(client)
    assert upstream.data_calls == 4


def test_settling_run_is_flagged_and_not_cached(upstream):
    upstream.bodies["marine_meta"]["last_run_availability_time"] = int(NOW.timestamp()) - 60
    client = upstream.client()
    assert get(client).model_run.marine.settling
    get(client)
    assert upstream.data_calls == 3  # marine twice, weather once


def test_land_masked_cell_is_an_error(upstream):
    hourly = upstream.bodies["marine"]["hourly"]
    hourly["swell_wave_height"] = [None] * len(hourly["time"])
    with pytest.raises(UpstreamError, match="on land"):
        get(upstream.client())


def test_retries_transient_failures(upstream):
    upstream.failures = [httpx.ConnectTimeout("slow"), httpx.Response(502)]
    assert get(upstream.client()).rows


def test_missing_run_time_is_an_error(upstream):
    del upstream.bodies["marine_meta"]["last_run_initialisation_time"]
    with pytest.raises(UpstreamError, match="no model run time"):
        get(upstream.client())


def test_rate_limit_is_not_retried():
    calls = []

    def handle(request):
        calls.append(request.url.path)
        return httpx.Response(429, text="limit")

    client = OpenMeteo(httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    with pytest.raises(UpstreamError, match="429"):
        get(client)
    assert len(calls) == len(set(calls))


@pytest.mark.parametrize("kwargs", [{"days": 0}, {"days": 8}, {"marine_model": "best_match"}])
def test_rejects_bad_arguments(upstream, kwargs):
    with pytest.raises(ValueError):
        get(upstream.client(), **kwargs)


def test_rain_between_rows_is_not_hidden(upstream):
    hourly = upstream.bodies["weather"]["hourly"]
    hourly["precipitation_probability"] = [0] * len(hourly["time"])
    ten_pm = int(datetime(2026, 12, 22, 9, tzinfo=UTC).timestamp())
    hourly["precipitation_probability"][hourly["time"].index(ten_pm)] = 80
    rows = get(upstream.client(), days=2).rows
    assert [r.precip_probability_pct for r in rows[:3]] == [0, 80, 0]


def test_rows_are_scored_for_a_profile(upstream):
    profile = load_profiles(ROOT / "config/profiles.example.yaml")["beginners"]
    forecast = score_forecast(SPOT, "beginners", profile, get(upstream.client()))
    assert forecast.profile == "beginners"
    assert forecast.model_run.marine.model == "meteofrance_wave"
    assert all(row.reason for row in forecast.rows)
    assert f"{forecast.rows[0].verdict}: " in format_table(SPOT, forecast)
