from pathlib import Path

import pytest
from starlette.testclient import TestClient

from surf_mcp.http import create_app
from surf_mcp.profiles import load_profiles
from surf_mcp.server import create_server
from surf_mcp.spots import load_spots

CONFIG = Path(__file__).parent.parent / "config"
TOKEN = "t" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}
HEADERS = {"Accept": "application/json, text/event-stream"}
CALL = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "surf_forecast", "arguments": {"spot_id": "paekakariki"}},
}


@pytest.fixture
def server(upstream, tmp_path):
    return create_server(
        load_spots(CONFIG / "spots.example.yaml"),
        load_profiles(CONFIG / "profiles.example.yaml"),
        upstream.client(),
        tmp_path / "log.db",
    )


@pytest.fixture
def http(server):
    app = create_app(server, TOKEN, "surf.example.com")
    with TestClient(app, base_url="https://surf.example.com") as client:
        yield client


def test_tool_call_with_token(http):
    response = http.post("/mcp", json=CALL, headers=HEADERS | AUTH)
    assert response.status_code == 200
    assert response.json()["result"]["structuredContent"]["spot"] == "paekakariki"


@pytest.mark.parametrize(
    "auth",
    [
        {},
        {"Authorization": ""},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer wrong"},
        {"Authorization": f"Bearer {TOKEN}x"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": TOKEN},
        {"Authorization": "Bearer é".encode()},
    ],
)
def test_bad_tokens_are_refused(http, upstream, auth):
    response = http.post("/mcp", json=CALL, headers=HEADERS | auth)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert upstream.data_calls == 0


def test_token_in_url_is_refused(http):
    assert http.post(f"/mcp?token={TOKEN}", json=CALL, headers=HEADERS).status_code == 401


def test_only_the_health_check_is_open(http):
    assert http.get("/healthz").text == "ok"
    for path in ("/", "/mcp", "/healthz/", "/nope"):
        assert http.get(path, follow_redirects=False).status_code == 401


@pytest.mark.parametrize("headers", [{"Host": "evil.example"}, {"Origin": "https://evil.example"}])
def test_unknown_host_or_origin_is_refused(http, headers):
    response = http.post("/mcp", json=CALL, headers=HEADERS | AUTH | headers)
    assert response.status_code in {403, 421}


@pytest.mark.parametrize(
    ("token", "host"),
    [("", "a.example"), ("short", "a.example"), (TOKEN, ""), (TOKEN, "https://a")],
)
def test_unsafe_settings_are_rejected(server, token, host):
    with pytest.raises(ValueError, match="SURF_MCP_"):
        create_app(server, token, host)
