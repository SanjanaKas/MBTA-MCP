"""End-to-end through the MCP protocol using the SDK's in-process client."""

import pytest
from mcp import Client

from mbta_mcp.client import MBTAClient
from mbta_mcp.server import create_server


@pytest.fixture
def server(cassette):
    return create_server(
        client_factory=lambda: MBTAClient(api_key="", transport=cassette.transport()),
        clock=lambda: cassette.recorded_at,
    )


async def test_lists_tools_with_descriptions_and_schemas(server):
    async with Client(server) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {"next_departures", "find_stop", "service_alerts", "plan_trip", "route_info"}
    for tool in tools.values():
        assert tool.description and len(tool.description) > 40
        assert tool.annotations.read_only_hint is True
        assert "ctx" not in tool.input_schema.get("properties", {})
    nd = tools["next_departures"].input_schema
    assert nd["required"] == ["stop"]
    assert nd["properties"]["limit"]["maximum"] == 10


async def test_call_next_departures(server):
    async with Client(server) as client:
        result = await client.call_tool("next_departures", {"stop": "Park St", "route": "Red"})
    assert not result.is_error
    text = result.content[0].text
    assert text.startswith("Park Street — as of")
    assert "Red Line" in text


async def test_api_failure_surfaces_as_tool_error():
    import httpx

    def down(request):
        raise httpx.ConnectError("offline")

    server = create_server(client_factory=lambda: MBTAClient(api_key="", transport=httpx.MockTransport(down)))
    async with Client(server) as client:
        result = await client.call_tool("service_alerts", {"route": "Red"})
    assert result.is_error
    assert "Could not reach the MBTA API" in result.content[0].text


async def test_routes_resource_and_prompt(server):
    async with Client(server) as client:
        resource = await client.read_resource("mbta://routes")
        prompt = await client.get_prompt("commute_check", {"origin": "Harvard", "destination": "Back Bay"})
    assert "Red\tRed Line\tSubway" in resource.contents[0].text
    assert "plan_trip" in prompt.messages[0].content.text
