"""Real client libraries of other projects, against simulated servers."""

import asyncio

import pytest
from langchain_openai import ChatOpenAI
from mcp import Client
from mcp.server import MCPServer

import replaydeck
from replaydeck.errors import DriftError, RecordingError
from replaydeck.store import RunStore
from tests.fake_api import FakeServer, completion


def ask_langchain(server):
    model = ChatOpenAI(
        model="model-a",
        api_key="unused",
        base_url="http://model.test/v1",
        http_client=replaydeck.http_client(transport=server),
    )
    return model.invoke("Hello").content


def test_langchain_records_and_replays(no_network):
    server = FakeServer(completion("Hi there"))
    with replaydeck.record("chain"):
        assert ask_langchain(server) == "Hi there"
    with replaydeck.replay("chain"):
        assert ask_langchain(server) == "Hi there"
    assert len(server.requests) == 1


async def use_mcp(server, *, connected=True):
    """List the tools and call two of them, one of which fails."""
    if not connected:
        return await call_tools(replaydeck.McpTools())
    async with Client(server) as client:
        return await call_tools(replaydeck.McpTools(client))


async def call_tools(tools):
    listed = await tools.list_tools()
    good = await tools.call_tool("add", {"a": 1, "b": 2})
    bad = await tools.call_tool("fail")
    return listed, good, bad


@pytest.fixture
def mcp_server():
    server = MCPServer("demo")
    server.calls = []

    @server.tool()
    def add(a: int, b: int) -> int:
        """Add two numbers."""
        server.calls.append((a, b))
        return a + b

    @server.tool()
    def fail() -> str:
        """Always fails."""
        raise ValueError("no luck")

    return server


def test_mcp_tools_replay_without_a_server(mcp_server, no_network):
    with replaydeck.record("mcp"):
        recorded = asyncio.run(use_mcp(mcp_server))
    assert [tool.name for tool in recorded[0].tools] == ["add", "fail"]
    assert recorded[1].content[0].text == "3"
    assert recorded[2].is_error
    names = [call.name for call in RunStore().load("mcp").calls]
    assert names == ["mcp tools/list", "add", "fail"]
    with replaydeck.replay("mcp"):
        assert asyncio.run(use_mcp(mcp_server, connected=False)) == recorded
    assert mcp_server.calls == [(1, 2)]


def test_changed_mcp_arguments_are_drift(mcp_server):
    with replaydeck.record("mcp"):
        asyncio.run(use_mcp(mcp_server))
    with pytest.raises(DriftError):
        with replaydeck.replay("mcp"):
            asyncio.run(replaydeck.McpTools().call_tool("add", {"a": 1, "b": 2}))


def test_mcp_tools_work_without_a_session(mcp_server):
    assert asyncio.run(use_mcp(mcp_server))[1].content[0].text == "3"
    with pytest.raises(RecordingError, match="connected MCP session"):
        asyncio.run(replaydeck.McpTools().call_tool("add"))


def test_a_tool_list_with_several_pages_is_refused(mcp_server):
    class Paged:
        async def list_tools(self):
            async with Client(mcp_server) as client:
                result = await client.list_tools()
                return result.model_copy(update={"next_cursor": "2"})

    with pytest.raises(RecordingError, match="several pages"):
        with replaydeck.record("mcp"):
            asyncio.run(replaydeck.McpTools(Paged()).list_tools())
