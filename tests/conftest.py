import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from surf_mcp.sources import open_meteo
from surf_mcp.sources.open_meteo import OpenMeteo
from surf_mcp.sources.open_meteo_tides import MODEL as TIDE_MODEL

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 22, 7, 0, tzinfo=UTC)  # 20:00 in Wellington


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


BODIES = ("marine", "weather", "tide", "marine_meta", "weather_meta", "tide_meta")


class Upstream:
    """Serves recorded responses and counts data requests."""

    def __init__(self) -> None:
        self.now = NOW
        self.data_calls = 0
        self.meta_calls = 0
        self.tide_calls = 0  # data and metadata
        self.tide_failure: httpx.Response | Exception | None = None
        self.fail_latitude: float | None = None
        self.failures: list[httpx.Response | Exception] = []
        self.bodies = {n: fixture(n) for n in BODIES}

    def handle(self, request: httpx.Request) -> httpx.Response:
        if TIDE_MODEL in str(request.url):
            return self.handle_tide(request)
        if self.failures:
            failure = self.failures.pop()
            if isinstance(failure, Exception):
                raise failure
            return failure
        kind = "marine" if request.url.host.startswith("marine") else "weather"
        if request.url.path.endswith("meta.json"):
            self.meta_calls += 1
            return httpx.Response(200, json=self.bodies[f"{kind}_meta"])
        if request.url.params["latitude"] == str(self.fail_latitude):
            return httpx.Response(400, text="bad point")
        self.data_calls += 1
        return httpx.Response(200, json=self.bodies[kind])

    def handle_tide(self, request: httpx.Request) -> httpx.Response:
        self.tide_calls += 1
        if isinstance(self.tide_failure, Exception):
            raise self.tide_failure
        if self.tide_failure:
            return self.tide_failure
        kind = "tide_meta" if request.url.path.endswith("meta.json") else "tide"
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
