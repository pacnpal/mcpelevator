"""A remote Server that serves only the modern Streamable HTTP revision."""

import asyncio
import json
from contextlib import asynccontextmanager

import httpx2
import pytest
from fastmcp import FastMCP
from fastmcp.tools import Tool
from fastmcp.utilities.tests import asgi_server

from app.bridge.host import build_proxy


@asynccontextmanager
async def remote_bridge(monkeypatch, upstream, *, modern_only=False):
    async with asgi_server(upstream, stateless_http=True, json_response=True) as peer:
        transport = httpx2.ASGITransport(app=peer.app)

        async def route_to_peer(_, request):
            if modern_only and request.headers.get("mcp-protocol-version") != "2026-07-28":
                body = json.loads(await request.aread())
                return httpx2.Response(400, json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "error": {"code": -32020, "message": "Missing MCP-Protocol-Version header"},
                })
            return await transport.handle_async_request(request)

        monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", route_to_peer)
        proxy = build_proxy({"transport": "streamable-http", "command": peer.url})
        async with asgi_server(proxy) as bridge:
            yield bridge


@pytest.fixture
async def calculator_bridge(monkeypatch):
    upstream = FastMCP("calculator")

    @upstream.tool
    def add_numbers(a: int, b: int) -> str:
        return f"The sum of {a} and {b} is {a + b}"

    async with remote_bridge(monkeypatch, upstream, modern_only=True) as bridge:
        yield bridge


async def test_stock_client_can_call_a_modern_only_remote_tool(calculator_bridge):
    async with calculator_bridge.client() as client:
        result = await client.call_tool("add_numbers", {"a": 2, "b": 3})
        assert result.content[0].text == "The sum of 2 and 3 is 5"


async def test_clients_on_different_revisions_can_share_a_modern_only_remote(calculator_bridge):
    async with (
        calculator_bridge.client(mode="legacy", roots=["file:///lab"]) as legacy,
        calculator_bridge.client() as modern,
    ):
        results = await asyncio.gather(
            legacy.call_tool("add_numbers", {"a": 7, "b": 1}),
            modern.call_tool("add_numbers", {"a": 2, "b": 3}),
        )
        assert [result.content[0].text for result in results] == [
            "The sum of 7 and 1 is 8", "The sum of 2 and 3 is 5"
        ]


async def test_legacy_client_can_see_a_remote_tools_handshake_task_support(monkeypatch):
    upstream = FastMCP("worker")

    def job() -> str:
        return "done"

    upstream.add_tool(Tool.from_function(job).model_copy(update={
        "execution": {"taskSupport": "required"}
    }))
    async with remote_bridge(monkeypatch, upstream) as bridge, bridge.client(mode="legacy") as client:
        [tool] = await client.list_tools()
        assert tool.execution is not None and tool.execution.task_support == "required"
