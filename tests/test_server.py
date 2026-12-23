import asyncio
from pathlib import Path

import pytest
from mcp.client import Client

from surf_mcp.profiles import load_profiles
from surf_mcp.server import create_server
from surf_mcp.spots import load_spots

CONFIG = Path(__file__).parent.parent / "config"


@pytest.fixture
def call(upstream, tmp_path):
    server = create_server(
        load_spots(CONFIG / "spots.example.yaml"),
        load_profiles(CONFIG / "profiles.example.yaml"),
        upstream.client(),
        tmp_path / "log.db",
    )

    def call(tool: str, **arguments):
        async def go():
            async with Client(server) as client:
                return await client.call_tool(tool, arguments)

        return asyncio.run(go())

    return call


def test_list_spots_by_region_ignores_macrons(call):
    rows = call("list_spots", region="kapiti").structured_content["rows"]
    assert [row["spot"] for row in rows] == ["paekakariki", "otaki-beach"]


def test_list_spots_shows_active_advisories(call):
    rows = call("list_spots").structured_content["rows"]
    assert {r["spot"] for r in rows if r["advisories"]} == {"titahi-bay"}


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("list_spots", {}),
        ("surf_forecast", {"spot_id": "paekakariki"}),
        ("best_sessions", {"profile": "beginners"}),
    ],
)
def test_common_response_fields(call, tool, arguments):
    result = call(tool, **arguments)
    assert not result.is_error
    body = result.structured_content
    assert {"spot", "generated_at", "model_run", "source", "rows"} <= body.keys()


def test_best_sessions_covers_all_spots(call):
    body = call("best_sessions", profile="beginners", window="dawn").structured_content
    status = {s["spot"]: s["status"] for s in body["spots"]}
    assert status.pop("titahi-bay") == "closed"
    assert set(status.values()) == {"ok"}
    assert body["model_run"].keys() == status.keys()


@pytest.mark.parametrize(
    ("tool", "arguments", "message"),
    [
        ("surf_forecast", {"spot_id": "nope"}, "choose from lyall-bay"),
        ("surf_forecast", {"spot_id": "paekakariki", "days": 9}, "7"),
        ("surf_forecast", {"spot_id": "paekakariki", "marine_model": "best_match"}, "choose from"),
        ("best_sessions", {"profile": "nope"}, "choose from intermediate_longboard"),
        ("list_spots", {"region": "nope"}, "Wairarapa"),
    ],
)
def test_mistakes_get_helpful_errors(call, tool, arguments, message):
    result = call(tool, **arguments)
    assert result.is_error
    assert message in result.content[0].text


def test_tool_schemas_list_valid_ids(upstream, tmp_path):
    spots = load_spots(CONFIG / "spots.example.yaml")
    profiles = load_profiles(CONFIG / "profiles.example.yaml")

    async def list_tools():
        async with Client(
            create_server(spots, profiles, upstream.client(), tmp_path / "log.db")
        ) as client:
            return {tool.name: tool.input_schema for tool in (await client.list_tools()).tools}

    schemas = asyncio.run(list_tools())
    profile = schemas["best_sessions"]["properties"]["profile"]
    assert profile["enum"] == list(profiles)
    assert profiles["beginners"].description in profile["description"]
    assert schemas["surf_forecast"]["properties"]["spot_id"]["enum"] == list(spots)
    assert list(spots) in [
        option.get("items", {}).get("enum")
        for option in schemas["best_sessions"]["properties"]["spot_ids"]["anyOf"]
    ]


def test_upstream_failure_is_explained(call, upstream):
    upstream.bodies["marine_meta"] = {}
    result = call("surf_forecast", spot_id="paekakariki")
    assert result.is_error
    assert "no model run time" in result.content[0].text
