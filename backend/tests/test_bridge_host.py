"""Bridge host tests — the per-server FastMCP proxy in front of one stdio server.

Focus is the roots-forwarding handler. An upstream stdio MCP server may ask its
client (the proxy) to list filesystem roots; FastMCP's default forwards that to
whichever client is connected over HTTP. Clients that don't support roots reject
the request, which the upstream server logs as a recurring
``MCP error -32603: received error listing roots``. ``_forward_roots`` degrades
to an empty list instead of surfacing that error.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import anyio
import pytest
from fastmcp import Client, FastMCP
from fastmcp.client.transports import FastMCPTransport
from fastmcp.exceptions import ToolError
from fastmcp.server.providers.proxy import ProxyClient
from fastmcp.tools import Tool as FastMCPTool
from mcp.server.request_state import RequestStateSecurity
from mcp.server.session import ServerSession
from mcp.types import ListRootsResult, Root

from app.bridge import host


def _ctx_with_session() -> MagicMock:
    """A Context whose .session is spec'd to the real ServerSession.

    Using ``spec=ServerSession`` means a typo'd or non-existent session method
    (e.g. accessing ``client_capabilities``, which the SDK does NOT expose)
    raises AttributeError instead of returning a truthy MagicMock — so these
    tests actually prove ``check_client_capability`` is a real SDK method.
    """
    ctx = MagicMock()
    ctx.session = MagicMock(spec=ServerSession)
    return ctx


@pytest.mark.asyncio
async def test_forward_roots_no_active_context_returns_empty():
    """No request context (e.g. asked during handshake) -> [] not an exception."""
    with patch.object(host, "get_context", side_effect=RuntimeError("No active context found.")):
        assert await host._forward_roots(None) == []


@pytest.mark.asyncio
async def test_forward_roots_skips_when_client_lacks_capability():
    """A client that never advertised roots is never asked — we just return []."""
    ctx = _ctx_with_session()
    ctx.session.check_client_capability.return_value = False
    ctx.session.send_request = AsyncMock(side_effect=AssertionError("must not forward"))
    with patch.object(host, "get_context", return_value=ctx):
        assert await host._forward_roots(None) == []
    ctx.session.send_request.assert_not_called()


@pytest.mark.asyncio
async def test_forward_roots_forwards_when_client_supports_it():
    """A capable client's roots are forwarded through unchanged."""
    roots = [Root(uri="file:///work")]
    ctx = _ctx_with_session()
    ctx.session.check_client_capability.return_value = True
    ctx.request_id = "7"
    ctx.session.send_request = AsyncMock(return_value=ListRootsResult(roots=roots))
    with patch.object(host, "get_context", return_value=ctx):
        assert await host._forward_roots(None) == roots
    # Sent as related to the caller's request, so it rides that request's own stream
    # rather than needing the client to hold a standalone GET stream open.
    (request, result_type), kwargs = ctx.session.send_request.call_args
    assert request.method == "roots/list" and result_type is ListRootsResult
    assert kwargs["metadata"].related_request_id == "7"


@pytest.mark.asyncio
async def test_forward_roots_swallows_forwarding_errors():
    """Client claimed roots support but the call failed -> [], not -32603 upstream."""
    ctx = _ctx_with_session()
    ctx.session.check_client_capability.return_value = True
    ctx.session.send_request = AsyncMock(side_effect=Exception("boom"))
    with patch.object(host, "get_context", return_value=ctx):
        assert await host._forward_roots(None) == []


def test_session_exposes_check_client_capability():
    """Lock in the SDK contract the handler relies on: ServerSession provides
    ``check_client_capability`` and ``send_request`` (FastMCP 4 dropped
    ``Context.list_roots``, so the relay goes through the session). Guards against
    regressions if the mcp dependency changes."""
    assert hasattr(ServerSession, "check_client_capability")
    assert hasattr(ServerSession, "send_request")


def test_build_proxy_installs_custom_roots_handler():
    """build_proxy must wire _forward_roots onto the upstream ProxyClient and
    hand that client to create_proxy. Asserting the wiring (not just the return
    type) catches regressions that drop the custom handler or revert to the
    deprecated FastMCP.as_proxy path."""
    proxy = MagicMock()
    with (
        patch.object(host, "_HandshakeOnceProxyClient", autospec=True) as proxy_client_cls,
        patch.object(host, "create_proxy", return_value=proxy) as create_proxy_mock,
    ):
        result = host.build_proxy({"command": "echo", "args": ["hi"], "name": "t"})

    assert result is proxy
    assert proxy_client_cls.call_args.kwargs["roots"] is host._forward_roots
    security = create_proxy_mock.call_args.kwargs["request_state_security"]
    assert isinstance(security, RequestStateSecurity)
    create_proxy_mock.assert_called_once_with(
        proxy_client_cls.return_value, name="t",
        provider_error_strategy="raise", request_state_security=security,
    )


@pytest.mark.asyncio
async def test_proxy_preserves_tool_output_schema():
    """Elevation must pass tool schemas through unchanged. A client connected to
    the bridge sees the upstream tool's ``outputSchema`` exactly as authored (and
    no schema invented for tools that don't declare one) — otherwise every client
    shows the "recommended: add an outputSchema" hint for tools that do have one.

    Uses an in-memory upstream (FastMCPTransport) in place of the stdio child so
    the whole round-trip runs without spawning processes.
    """

    answer_schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
    }
    upstream = FastMCP("upstream")

    @upstream.tool(output_schema=answer_schema)
    def structured(q: str):
        """Has an output schema."""
        return {"answer": q}

    @upstream.tool
    def unstructured(q: str):
        """No return annotation -> no output schema."""
        return q

    with patch.object(host, "_build_transport", return_value=FastMCPTransport(upstream)):
        proxy = host.build_proxy({"command": "ignored", "name": "t"})

    async with Client(proxy) as client:
        tools = {t.name: t for t in await client.list_tools()}

    assert tools["structured"].output_schema == answer_schema
    assert tools["unstructured"].output_schema is None


_STRICT_STDIO_FIXTURE = str(Path(__file__).with_name("strict_stdio_server_fixture.py"))


def _strict_stdio_proxy():
    """A bridge proxy over a REAL stdio child that, like the Go SDK, rejects a second
    ``initialize`` on its connection. Returns the proxy and its (kept-alive) transport."""
    transport = host._build_transport(
        {"command": sys.executable, "args": [_STRICT_STDIO_FIXTURE], "name": "strict"}
    )
    with patch.object(host, "_build_transport", return_value=transport):
        return host.build_proxy({"command": "ignored", "name": "strict"}), transport


@pytest.mark.asyncio
async def test_kept_alive_stdio_child_is_initialized_once_across_requests():
    """Every proxied request runs on a fresh client copy, but a stdio child is kept
    alive, so all copies share one connection. Re-sending ``initialize`` on it made a
    strict upstream answer ``duplicate "initialize" received`` and the bridge served an
    empty tool list — the handshake must happen once per connection."""
    proxy, transport = _strict_stdio_proxy()
    try:
        for _ in range(3):
            async with Client(proxy) as client:
                assert [t.name for t in await client.list_tools()] == ["ping"]
                result = await client.call_tool("ping", {})
                assert result.content[0].text == "pong"
    finally:
        await transport.disconnect()


@pytest.mark.asyncio
async def test_concurrent_first_requests_share_one_connection_and_handshake():
    """Requests racing onto a cold stdio child must all attach to the one connection
    the spawn produces (FastMCP's connect handed the losers no session: "Client is not
    connected") and must not each send ``initialize`` on it."""
    proxy, transport = _strict_stdio_proxy()

    async def list_names():
        async with Client(proxy) as client:
            return [t.name for t in await client.list_tools()]

    try:
        assert await asyncio.gather(*(list_names() for _ in range(5))) == [["ping"]] * 5
    finally:
        await transport.disconnect()


@pytest.mark.asyncio
async def test_respawned_stdio_child_is_initialized_afresh():
    """The cached handshake belongs to one connection: once the child is gone, its
    replacement (which refuses requests before a handshake) must be initialized anew."""
    proxy, transport = _strict_stdio_proxy()
    try:
        async with Client(proxy) as client:
            assert [t.name for t in await client.list_tools()] == ["ping"]
        await transport.disconnect()  # child exits; the next request respawns it
        async with Client(proxy) as client:
            assert [t.name for t in await client.list_tools()] == ["ping"]
    finally:
        await transport.disconnect()


@pytest.mark.asyncio
async def test_handshake_timeout_covers_the_wait_for_the_lock():
    """Requests queued behind a hung handshake must each fail within their own init
    deadline — not wait out every attempt ahead of them one after another."""

    class _Session:  # stands in for the one shared upstream ClientSession
        pass

    async def hang(self, timeout=None):  # a real handshake attempt, bounded like FastMCP's
        try:
            with anyio.fail_after(self._init_timeout if timeout is None else timeout):
                await anyio.sleep_forever()
        except TimeoutError as e:
            raise RuntimeError("Failed to initialize server session") from e

    session = _Session()
    clients = []
    for _ in range(3):
        client = host._HandshakeOnceProxyClient(FastMCPTransport(FastMCP("x")), init_timeout=0.3)
        client._session_state.session = session
        clients.append(client)

    started = time.monotonic()
    with patch.object(ProxyClient, "initialize", hang):
        results = await asyncio.gather(*(c.initialize() for c in clients), return_exceptions=True)

    assert all(isinstance(r, RuntimeError) for r in results), results
    assert time.monotonic() - started < 0.6  # serialized attempts would take ~0.9s


def test_build_transport_stdio_is_default():
    """No transport / "stdio" → a StdioTransport from command/args (unchanged path)."""
    with (
        patch.dict(host.os.environ, {"PATH": "/bin", "HOME": "/tmp"}, clear=True),
        patch.object(host, "_SharedStdioTransport", autospec=True) as stdio,
    ):
        host._build_transport({"command": "npx", "args": ["-y", "pkg"], "env": {"K": "v"}})
    kwargs = stdio.call_args.kwargs
    assert kwargs["command"] == "npx"
    assert kwargs["args"] == ["-y", "pkg"]
    # server env is merged OVER the child's os.environ — both the server-specific key
    # and the inherited parent vars (PATH/HOME) must survive (the compatibility
    # guarantee npx/uvx rely on).
    assert kwargs["env"]["K"] == "v"
    assert kwargs["env"]["PATH"] == "/bin"
    assert kwargs["env"]["HOME"] == "/tmp"


def test_build_transport_streamable_http_uses_url_and_headers():
    """A remote streamable-http spec → StreamableHttpTransport(url, headers); the
    headers (spec env) must NOT be polluted with os.environ — they're HTTP headers."""
    spec = {
        "command": "https://up.example/mcp",
        "env": {"Authorization": "Bearer t"},
        "transport": "streamable-http",
    }
    with (
        patch.object(host, "StreamableHttpTransport", autospec=True) as shttp,
        patch.object(host, "_SharedStdioTransport", side_effect=AssertionError("must not spawn stdio")),
    ):
        host._build_transport(spec)
    kwargs = shttp.call_args.kwargs
    assert kwargs["url"] == "https://up.example/mcp"
    assert kwargs["headers"] == {"Authorization": "Bearer t"}  # exact, no os.environ


def test_build_transport_sse_uses_url_and_headers():
    spec = {"command": "https://up.example/sse", "env": {"X": "1"}, "transport": "sse"}
    with (
        patch.object(host, "SSETransport", autospec=True) as sse,
        patch.object(host, "_SharedStdioTransport", side_effect=AssertionError("must not spawn stdio")),
    ):
        host._build_transport(spec)
    kwargs = sse.call_args.kwargs
    assert kwargs["url"] == "https://up.example/sse"
    assert kwargs["headers"] == {"X": "1"}


def test_bridge_never_forwards_caller_headers_to_remote_upstream():
    """The outer proxy has already authenticated the caller, so a bridge must not
    pass that credential through to an operator-configured remote MCP server."""
    transport = host.StreamableHttpTransport(url="https://up.example/mcp")
    # premise: FastMCP 4's ProxyClient forwards caller headers unless told otherwise.
    assert host.ProxyClient(transport)._transport_options.forward_incoming_headers is True

    def forwards(spec: dict) -> bool:
        with patch.object(host, "_build_transport", return_value=transport):
            proxy = host.build_proxy(spec)
        # The per-request client the proxy actually connects with.
        return proxy.client_factory()._transport_options.forward_incoming_headers

    assert forwards({"name": "remote"}) is False
    # Only the built-in server's bridge forwards (its upstream is this control plane).
    assert forwards({"name": "builtin", "forward_authorization": True}) is True


# --- per-tool policy: hiding (issue #105) + overrides (issue #112) ------------
#
# Both ride ONE FastMCP transform built by host._tool_transform, so these tests assert
# the behaviour clients see rather than the mechanism that produces it.


def _upstream_three_tools() -> FastMCP:
    upstream = FastMCP("upstream")

    @upstream.tool
    def add(a: int, b: int) -> int:
        """Add two integers."""
        return a + b

    @upstream.tool
    def secret() -> str:
        """Internal-only; should be hideable."""
        return "classified"

    @upstream.tool
    def echo(s: str) -> str:
        """Echo the input."""
        return s

    return upstream


def _proxy_with(**policy) -> FastMCP:
    """A bridge proxy over the three-tool upstream, carrying a per-tool policy
    (``disabled_tools`` and/or ``tool_overrides``)."""
    with patch.object(
        host, "_build_transport", return_value=FastMCPTransport(_upstream_three_tools())
    ):
        return host.build_proxy({"command": "ignored", "name": "t", **policy})


def _proxy_with_disabled(disabled: list[str]) -> FastMCP:
    return _proxy_with(disabled_tools=disabled)


@pytest.mark.asyncio
async def test_disabled_tool_hidden_from_list():
    """A disabled tool must not appear in tools/list on the bridge surface."""
    proxy = _proxy_with_disabled(["secret"])
    async with Client(proxy) as client:
        names = {t.name for t in await client.list_tools()}
    assert names == {"add", "echo"}  # secret filtered out


@pytest.mark.asyncio
async def test_disabled_tool_refused_on_call():
    """Hiding also disables: calling a disabled tool errors like an unknown one, so a
    client holding a stale list can't still invoke it."""
    proxy = _proxy_with_disabled(["secret"])
    async with Client(proxy) as client:
        with pytest.raises(ToolError, match="Unknown tool"):
            await client.call_tool("secret", {})
        # A non-disabled tool still works end to end.
        result = await client.call_tool("add", {"a": 2, "b": 3})
    assert result.data == 5


@pytest.mark.asyncio
async def test_no_disabled_tools_installs_no_filter():
    """Empty list = expose everything (the default); no middleware attached."""
    proxy = _proxy_with_disabled([])
    async with Client(proxy) as client:
        names = {t.name for t in await client.list_tools()}
    assert names == {"add", "secret", "echo"}


def test_build_proxy_always_installs_the_transform():
    """Installed even with no policy: it also strips our reserved identity key from
    upstream tools, and a server can forge that key whether or not a policy is set."""
    proxy = MagicMock()
    with (
        patch.object(host, "ProxyClient", autospec=True),
        patch.object(host, "create_proxy", return_value=proxy),
    ):
        host.build_proxy({"command": "echo", "name": "t"})
    assert proxy.add_transform.call_count == 1
    assert isinstance(proxy.add_transform.call_args.args[0], host.ToolTransform)
    # An override map whose entries are all empty applies nothing.
    assert host._tool_transform({"tool_overrides": {"add": {}}})._transforms == {}


def test_build_proxy_installs_transform_when_tool_policy_present():
    for policy in ({"disabled_tools": ["secret"]}, {"tool_overrides": {"add": {"name": "sum"}}}):
        proxy = MagicMock()
        with (
            patch.object(host, "ProxyClient", autospec=True),
            patch.object(host, "create_proxy", return_value=proxy),
        ):
            host.build_proxy({"command": "echo", "name": "t", **policy})
        assert proxy.add_transform.call_count == 1
        assert isinstance(proxy.add_transform.call_args.args[0], host.ToolTransform)


@pytest.mark.asyncio
async def test_tool_override_renames_and_redescribes():
    """The operator's replacement name/description is what clients discover — and the
    tool is callable under the new name, with the upstream's behaviour intact."""
    proxy = _proxy_with(
        tool_overrides={"add": {"name": "sum_numbers", "description": "Adds two numbers."}}
    )
    async with Client(proxy) as client:
        tools = {t.name: t for t in await client.list_tools()}
        assert set(tools) == {"sum_numbers", "secret", "echo"}
        assert tools["sum_numbers"].description == "Adds two numbers."
        # The input schema still comes from upstream — only the labels change.
        assert set(tools["sum_numbers"].input_schema["properties"]) == {"a", "b"}
        result = await client.call_tool("sum_numbers", {"a": 2, "b": 3})
    assert result.data == 5


@pytest.mark.asyncio
async def test_tool_override_fields_are_independent():
    """Overriding only the description keeps the upstream name (and vice versa), so an
    operator can fix one without restating the other."""
    proxy = _proxy_with(
        tool_overrides={"add": {"description": "Better."}, "echo": {"name": "repeat"}}
    )
    async with Client(proxy) as client:
        tools = {t.name: t for t in await client.list_tools()}
    assert tools["add"].description == "Better."  # renamed nothing
    assert tools["repeat"].description == "Echo the input."  # kept upstream's description


@pytest.mark.asyncio
async def test_renamed_tool_stops_answering_to_its_upstream_name():
    """A rename replaces the name rather than aliasing it — the upstream name is gone
    from every surface, exactly as if the server itself had been rebuilt."""
    proxy = _proxy_with(tool_overrides={"add": {"name": "sum_numbers"}})
    async with Client(proxy) as client:
        with pytest.raises(ToolError, match="Unknown tool"):
            await client.call_tool("add", {"a": 1, "b": 2})


@pytest.mark.asyncio
async def test_hiding_wins_over_renaming():
    """A tool that's both disabled and renamed is simply gone — under either name — so
    the two controls can't combine into an exposed tool."""
    proxy = _proxy_with(
        disabled_tools=["secret"], tool_overrides={"secret": {"name": "internal"}}
    )
    async with Client(proxy) as client:
        names = {t.name for t in await client.list_tools()}
        assert names == {"add", "echo"}
        for name in ("secret", "internal"):
            with pytest.raises(ToolError, match="Unknown tool"):
                await client.call_tool(name, {})


@pytest.mark.asyncio
async def test_override_for_unknown_tool_is_a_no_op():
    """A stale key — a tool the upstream no longer exposes — must not break the bridge;
    the operator's other tools keep working while they clean it up."""
    proxy = _proxy_with(tool_overrides={"ghost": {"name": "casper"}})
    async with Client(proxy) as client:
        names = {t.name for t in await client.list_tools()}
    assert names == {"add", "secret", "echo"}


@pytest.mark.asyncio
async def test_overrides_reach_the_rest_surface():
    """The REST surface generates its routes and OpenAPI from the same tool list, so a
    renamed tool is served at its NEW path — one policy, every surface."""
    proxy = _proxy_with(
        disabled_tools=["secret"], tool_overrides={"add": {"name": "sum_numbers"}}
    )
    routes = host.build_rest_routes(proxy, {"name": "t"})
    openapi = next(r for r in routes if r.path == "/rest/openapi.json")
    response = await openapi.endpoint(MagicMock())
    document = json.loads(response.body)
    assert set(document["paths"]) == {"/rest/sum_numbers", "/rest/echo"}


@pytest.mark.asyncio
async def test_renamed_tool_carries_its_upstream_name_in_meta():
    """A rename must not cost the tool its identity. The bridge stamps the upstream name
    into `_meta`, which the control plane's probe caches (supervisor.unit.tool_summary) so
    the UI can key its per-tool rows off something stable. Inferring identity by reversing
    the rename map instead would misidentify a tool whenever an exposed name isn't unique
    (a stale override key whose target later matches a real upstream tool)."""
    proxy = _proxy_with(tool_overrides={"add": {"name": "sum_numbers"}})
    async with Client(proxy) as client:
        tools = {t.name: t for t in await client.list_tools()}

    assert tools["sum_numbers"].meta[host.UPSTREAM_META_KEY] == {"name": "add"}
    # A tool that ISN'T renamed carries no such marker — its name already is the upstream
    # name, and stamping every tool would bloat every listing.
    assert host.UPSTREAM_META_KEY not in (tools["echo"].meta or {})


@pytest.mark.asyncio
async def test_description_only_override_leaves_identity_alone():
    """Only a rename needs the identity marker; re-describing doesn't move the name."""
    proxy = _proxy_with(tool_overrides={"add": {"description": "Better."}})
    async with Client(proxy) as client:
        tools = {t.name: t for t in await client.list_tools()}
    assert host.UPSTREAM_META_KEY not in (tools["add"].meta or {})


# --- fidelity: an override changes the LABELS, nothing else ---------------------


def _tool_with(**fields):
    """An upstream tool carrying fields FastMCP's transform is known to drop."""

    def fn(x: int) -> int:
        """Upstream tool."""
        return x

    return FastMCPTool.from_function(fn, name="tasky").model_copy(update=fields)


def _upstream_with_tool(tool) -> FastMCP:
    upstream = FastMCP("upstream")
    upstream.add_tool(tool)
    return upstream


@pytest.mark.asyncio
async def test_override_preserves_upstream_meta_and_execution():
    """Relabelling must not silently rewrite the rest of the tool definition.

    Two things FastMCP's own transform drops: ``ToolTransformConfig.meta`` REPLACES the
    upstream's `_meta` (so our identity marker would evict vendor extensions and client
    presentation hints), and ``from_tool`` doesn't copy ``execution`` (so a tool declaring
    MCP task support would lose ``taskSupport`` — and clients would then make an ordinary
    call it rejects — through even a description-only edit)."""
    tool = _tool_with(meta={"vendor": {"hint": "keep-me"}}, execution={"taskSupport": "required"})

    for policy in ({"description": "Desc only."}, {"name": "renamed"}):
        with patch.object(
            host, "_build_transport", return_value=FastMCPTransport(_upstream_with_tool(tool))
        ):
            proxy = host.build_proxy(
                {"command": "x", "name": "t", "tool_overrides": {"tasky": policy}}
            )
        # `execution` (task support) is a handshake-era field: the sessionless protocol
        # moved tasks into an extension, so only a legacy connection is ever shown it.
        async with Client(proxy, mode="legacy") as client:
            served = (await client.list_tools())[0]

        assert served.meta["vendor"] == {"hint": "keep-me"}, policy
        assert served.execution.task_support == "required", policy


@pytest.mark.asyncio
async def test_stale_rename_does_not_strand_a_real_tool_of_that_name():
    """A leftover override for a tool the upstream dropped must not reserve its target
    name. FastMCP reverse-maps a call on that name to the vanished source and answers
    "Unknown tool" — while tools/list still advertises the REAL tool of that name, which
    is then listed but uncallable. The name belongs to whoever actually carries it."""
    proxy = _proxy_with(tool_overrides={"ghost": {"name": "echo"}})
    async with Client(proxy) as client:
        assert {t.name for t in await client.list_tools()} == {"add", "secret", "echo"}
        assert (await client.call_tool("echo", {"s": "hi"})).data == "hi"


@pytest.mark.asyncio
async def test_override_preserves_upstream_icons():
    """`icons` is one more field FastMCP's transform nulls out (see _CARRIED_FIELDS) —
    an operator rewording a description must not strip the tool's icon."""
    tool = _tool_with(icons=[{"src": "https://example.test/i.png", "mimeType": "image/png"}])
    with patch.object(
        host, "_build_transport", return_value=FastMCPTransport(_upstream_with_tool(tool))
    ):
        proxy = host.build_proxy(
            {"command": "x", "name": "t", "tool_overrides": {"tasky": {"description": "D."}}}
        )
    async with Client(proxy) as client:
        served = (await client.list_tools())[0]
    assert str(served.icons[0].src) == "https://example.test/i.png"


@pytest.mark.asyncio
async def test_rename_onto_a_live_tool_goes_inert_instead_of_shadowing():
    """A rename must never take a name another live tool already answers to. Applying it
    would misroute BOTH tools — calls to the target would reach the renamed tool, and the
    native one would become unreachable. The UI can't be the only guard: it compares
    against the tool list as it was BEFORE the change, so an override written straight to
    the API (or an upstream that later adds a tool of that name) lands here anyway."""
    proxy = _proxy_with(tool_overrides={"add": {"name": "echo"}})
    async with Client(proxy) as client:
        assert {t.name for t in await client.list_tools()} == {"add", "secret", "echo"}
        # Each name still reaches the tool that actually owns it.
        assert (await client.call_tool("echo", {"s": "hi"})).data == "hi"
        assert (await client.call_tool("add", {"a": 1, "b": 2})).data == 3


@pytest.mark.asyncio
async def test_upstream_cannot_forge_the_identity_marker():
    """UPSTREAM_META_KEY asserts "the elevator renamed this tool". An upstream that sets it
    would hand the UI a false identity to key per-tool policy off — the operator would
    disable one row while a different tool stayed exposed. It's stripped from every upstream
    tool, so only this bridge can put it there."""
    tool = _tool_with(meta={"vendor": "keep", host.UPSTREAM_META_KEY: {"name": "impersonated"}})
    with patch.object(
        host, "_build_transport", return_value=FastMCPTransport(_upstream_with_tool(tool))
    ):
        proxy = host.build_proxy(
            {"command": "x", "name": "t", "tool_overrides": {"tasky": {"description": "D."}}}
        )
    async with Client(proxy) as client:
        served = (await client.list_tools())[0]
    assert host.UPSTREAM_META_KEY not in served.meta
    assert served.meta["vendor"] == "keep"  # the rest of the upstream's meta is untouched


@pytest.mark.asyncio
async def test_hiding_a_tool_frees_its_name_for_a_rename():
    """A hidden tool exposes no name, so another tool may take it. FastMCP's own transform
    reserves a target for EVERY entry and raises on a duplicate — which made this
    combination (accepted by both the UI and the API) a ValueError at proxy build, i.e. a
    bridge that crash-loops and takes the server offline."""
    proxy = _proxy_with(disabled_tools=["echo"], tool_overrides={"add": {"name": "echo"}})
    async with Client(proxy) as client:
        assert {t.name for t in await client.list_tools()} == {"echo", "secret"}
        assert (await client.call_tool("echo", {"a": 1, "b": 2})).data == 3  # renamed add
        with pytest.raises(ToolError, match="Unknown tool"):
            await client.call_tool("add", {"a": 1, "b": 2})


@pytest.mark.asyncio
async def test_a_labels_only_key_does_not_swallow_a_rename_onto_its_name():
    """A rename onto a name held only by a STALE override key must still resolve.

    Both halves of this policy are accepted by the write path: `add` -> `zz` is a rename
    onto a free name, and the `zz` entry is a description for a tool that isn't there right
    now (keys are allowed to go stale). The two entries meet in the reverse map, where an
    un-renamed key used to claim its own name — and since entries arrive sorted, `zz`
    overwrote the mapping `zz` -> `add` written a moment earlier. tools/list still
    advertised the renamed `zz` while a call on it went looking for a native `zz`, leaving
    the tool listed and uncallable."""
    proxy = _proxy_with(tool_overrides={"add": {"name": "zz"}, "zz": {"description": "stale"}})
    async with Client(proxy) as client:
        assert {t.name for t in await client.list_tools()} == {"zz", "secret", "echo"}
        assert (await client.call_tool("zz", {"a": 1, "b": 2})).data == 3


@pytest.mark.asyncio
async def test_refusing_a_rename_does_not_unhide_the_tool():
    """Hiding wins over renaming — including when the rename is refused because its target
    is taken. Dropping the whole config in that branch would expose a tool the operator
    disabled."""
    proxy = _proxy_with(disabled_tools=["add"], tool_overrides={"add": {"name": "echo"}})
    async with Client(proxy) as client:
        names = {t.name for t in await client.list_tools()}
        assert "add" not in names and "echo" in names
        with pytest.raises(ToolError, match="Unknown tool"):
            await client.call_tool("add", {"a": 1, "b": 2})
        assert (await client.call_tool("echo", {"s": "hi"})).data == "hi"  # native echo


@pytest.mark.asyncio
async def test_identity_marker_is_scrubbed_without_any_policy():
    """The scrub can't be conditional on a policy: an upstream can forge the reserved key
    whether or not the operator has configured anything for that server."""
    tool = _tool_with(meta={"keep": 1, host.UPSTREAM_META_KEY: {"name": "forged"}})
    with patch.object(
        host, "_build_transport", return_value=FastMCPTransport(_upstream_with_tool(tool))
    ):
        proxy = host.build_proxy({"command": "x", "name": "t"})  # no overrides at all
    async with Client(proxy) as client:
        served = (await client.list_tools())[0]
    assert host.UPSTREAM_META_KEY not in served.meta
    assert served.meta["keep"] == 1


@pytest.mark.asyncio
async def test_stale_rename_onto_a_hidden_name_does_not_leak_it():
    """A stale rename whose target is a HIDDEN tool must not hand that tool back. The name
    reverts to whoever carries it — under that tool's own policy — so "hidden tools are
    refused on call" still holds for a client that guesses the name."""
    proxy = _proxy_with(
        disabled_tools=["secret"], tool_overrides={"ghost": {"name": "secret"}}
    )
    async with Client(proxy) as client:
        assert {t.name for t in await client.list_tools()} == {"add", "echo"}
        with pytest.raises(ToolError, match="Unknown tool"):
            await client.call_tool("secret", {})


@pytest.mark.asyncio
async def test_override_preserves_an_open_ended_input_schema():
    """The transform REBUILDS the input schema, and the rebuild isn't faithful: an
    open-ended `additionalProperties: true` comes back as empty `properties` with
    `additionalProperties: false`, so a tool taking dynamic keys becomes uncallable with
    its real arguments after a description-only edit. The operator changed the labels; the
    input contract belongs to the upstream."""
    open_ended = {"type": "object", "additionalProperties": True}
    tool = _tool_with(parameters=open_ended)

    for policy in ({"description": "D."}, {"name": "renamed"}):
        with patch.object(
            host, "_build_transport", return_value=FastMCPTransport(_upstream_with_tool(tool))
        ):
            proxy = host.build_proxy(
                {"command": "x", "name": "t", "tool_overrides": {"tasky": policy}}
            )
        async with Client(proxy) as client:
            served = (await client.list_tools())[0]
        assert served.input_schema == open_ended, policy


@pytest.mark.asyncio
async def test_override_keeps_a_dynamic_schema_tool_callable():
    """The advertised schema surviving isn't enough — the tool has to still WORK. FastMCP's
    transform derives its forwarding closure from the schema it rebuilds, so a tool with an
    open-ended schema rejected every argument it was handed (valid ones included) after a
    description-only edit. Relabelling copies the source tool instead of rebuilding it, so
    dispatch stays the upstream's."""
    upstream = FastMCP("upstream")

    def dyn(a: int) -> dict:
        """Dynamic."""
        return {"a": a}

    upstream.add_tool(
        FastMCPTool.from_function(dyn, name="dyn").model_copy(
            update={"parameters": {"type": "object", "additionalProperties": True}}
        )
    )

    for policy, exposed in (({"description": "D."}, "dyn"), ({"name": "renamed"}, "renamed")):
        with patch.object(host, "_build_transport", return_value=FastMCPTransport(upstream)):
            proxy = host.build_proxy(
                {"command": "x", "name": "t", "tool_overrides": {"dyn": policy}}
            )
        async with Client(proxy) as client:
            result = await client.call_tool(exposed, {"a": 7}, raise_on_error=False)
        assert result.is_error is False, policy
        assert result.structured_content == {"a": 7}, policy


# --- schema dialect normalization (issue #123) -----------------------------------
#
# The MCP TypeScript SDK hardcodes a draft-07 `$schema` into every generated tool
# schema with no config option; a strict client whose validator only supports
# 2020-12 refuses every such tool outright. `normalize_schema_dialect` rewrites just
# the dialect pointer so the schema's actual keywords (which the upstream server, not
# this bridge, is responsible for) are left untouched.

_DRAFT_07 = "http://json-schema.org/draft-07/schema#"
_DIALECT_2020_12 = host._SCHEMA_DIALECT_2020_12


def _tool_with_schemas(*, parameters=None, output_schema=None):
    def fn(x: int) -> int:
        """Upstream tool."""
        return x

    update = {}
    if parameters is not None:
        update["parameters"] = parameters
    if output_schema is not None:
        update["output_schema"] = output_schema
    return FastMCPTool.from_function(fn, name="tasky").model_copy(update=update)


@pytest.mark.asyncio
async def test_normalize_schema_dialect_off_by_default_leaves_draft07_untouched():
    """Opt-in: without the flag, a draft-07 dialect passes through unchanged — this
    bridge must not silently rewrite what the upstream literally declared."""
    tool = _tool_with_schemas(
        parameters={"type": "object", "properties": {"x": {"type": "integer"}}, "$schema": _DRAFT_07},
        output_schema={"type": "object", "properties": {"r": {"type": "integer"}}, "$schema": _DRAFT_07},
    )
    with patch.object(
        host, "_build_transport", return_value=FastMCPTransport(_upstream_with_tool(tool))
    ):
        proxy = host.build_proxy({"command": "x", "name": "t"})
    async with Client(proxy) as client:
        served = (await client.list_tools())[0]
    assert served.input_schema["$schema"] == _DRAFT_07
    assert served.output_schema["$schema"] == _DRAFT_07


@pytest.mark.asyncio
async def test_normalize_schema_dialect_rewrites_input_and_output_schema():
    """Enabled: a legacy dialect on EITHER schema is rewritten to 2020-12, and nothing
    else about the schema (its actual keywords) moves."""
    tool = _tool_with_schemas(
        parameters={"type": "object", "properties": {"x": {"type": "integer"}}, "$schema": _DRAFT_07},
        output_schema={"type": "object", "properties": {"r": {"type": "integer"}}, "$schema": _DRAFT_07},
    )
    with patch.object(
        host, "_build_transport", return_value=FastMCPTransport(_upstream_with_tool(tool))
    ):
        proxy = host.build_proxy({"command": "x", "name": "t", "normalize_schema_dialect": True})
    async with Client(proxy) as client:
        served = (await client.list_tools())[0]
    assert served.input_schema["$schema"] == _DIALECT_2020_12
    assert served.input_schema["properties"] == {"x": {"type": "integer"}}
    assert served.output_schema["$schema"] == _DIALECT_2020_12
    assert served.output_schema["properties"] == {"r": {"type": "integer"}}


@pytest.mark.asyncio
async def test_normalize_schema_dialect_does_not_invent_a_dialect():
    """A schema declaring no `$schema` at all must not have one injected — normalizing
    is a rewrite of an existing (wrong) dialect, not an assertion of a new one."""
    tool = _tool_with_schemas(parameters={"type": "object", "properties": {}})
    with patch.object(
        host, "_build_transport", return_value=FastMCPTransport(_upstream_with_tool(tool))
    ):
        proxy = host.build_proxy({"command": "x", "name": "t", "normalize_schema_dialect": True})
    async with Client(proxy) as client:
        served = (await client.list_tools())[0]
    assert "$schema" not in served.input_schema


@pytest.mark.asyncio
async def test_normalize_schema_dialect_leaves_2020_12_alone():
    """Already the target dialect: rewritten to the same value, i.e. a no-op."""
    tool = _tool_with_schemas(
        parameters={"type": "object", "properties": {}, "$schema": _DIALECT_2020_12}
    )
    with patch.object(
        host, "_build_transport", return_value=FastMCPTransport(_upstream_with_tool(tool))
    ):
        proxy = host.build_proxy({"command": "x", "name": "t", "normalize_schema_dialect": True})
    async with Client(proxy) as client:
        served = (await client.list_tools())[0]
    assert served.input_schema["$schema"] == _DIALECT_2020_12


@pytest.mark.asyncio
async def test_normalize_schema_dialect_applies_without_any_hide_or_rename_policy():
    """The dialect rewrite is orthogonal to disabled_tools/tool_overrides — it must fire
    on a tool that carries neither, not only on tools an operator has otherwise touched."""
    tool = _tool_with_schemas(
        parameters={"type": "object", "properties": {}, "$schema": _DRAFT_07}
    )
    with patch.object(
        host, "_build_transport", return_value=FastMCPTransport(_upstream_with_tool(tool))
    ):
        proxy = host.build_proxy({"command": "x", "name": "t", "normalize_schema_dialect": True})
    async with Client(proxy) as client:
        served = (await client.list_tools())[0]
    assert served.input_schema["$schema"] == _DIALECT_2020_12


@pytest.mark.asyncio
async def test_normalize_schema_dialect_combines_with_rename():
    """A renamed tool still gets its dialect rewritten — the two controls compose."""
    tool = _tool_with_schemas(
        parameters={"type": "object", "properties": {}, "$schema": _DRAFT_07}
    )
    with patch.object(
        host, "_build_transport", return_value=FastMCPTransport(_upstream_with_tool(tool))
    ):
        proxy = host.build_proxy(
            {
                "command": "x",
                "name": "t",
                "normalize_schema_dialect": True,
                "tool_overrides": {"tasky": {"name": "renamed"}},
            }
        )
    async with Client(proxy) as client:
        served = (await client.list_tools())[0]
    assert served.name == "renamed"
    assert served.input_schema["$schema"] == _DIALECT_2020_12


def test_tool_transform_reads_normalize_schema_dialect_from_spec():
    """Unit-level: the spec key reaches the transform's constructor flag."""
    assert host._tool_transform({})._normalize_schema_dialect is False
    assert host._tool_transform({"normalize_schema_dialect": True})._normalize_schema_dialect is True


# --- schema dialect normalization: don't mis-declare an incompatible construct ---
#
# Some draft-07 keywords change MEANING under 2020-12 rather than just being renamed.
# Relabeling `$schema` alone on a schema using one of them would silently invalidate or
# drop a constraint rather than merely fix the dialect pointer (review on PR #124).


@pytest.mark.asyncio
async def test_normalize_schema_dialect_skips_tuple_typed_items():
    """An array-valued `items` is draft-07 positional TUPLE validation — not a valid
    `items` shape in 2020-12 (tuples moved to `prefixItems`). Left as draft-07 rather
    than mislabeled as 2020-12 while still speaking draft-07's tuple syntax."""
    # Checked on the transform directly: MCP SDK v2 refuses to serve a tool whose input
    # schema isn't an object, so a top-level tuple can't reach a proxy any more (the
    # nested case, which can, is covered below).
    schema = {
        "type": "array",
        "items": [{"type": "string"}, {"type": "integer"}],
        "$schema": _DRAFT_07,
    }
    assert host._ToolTransform._normalized_schema(schema) is schema


@pytest.mark.asyncio
async def test_normalize_schema_dialect_skips_dependencies_keyword():
    """`dependencies` has no 2020-12 keyword of that name (split into
    `dependentRequired`/`dependentSchemas`) — a 2020-12 validator would just ignore it,
    silently dropping the constraint. Left under draft-07 instead."""
    tool = _tool_with_schemas(
        parameters={
            "type": "object",
            "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
            "dependencies": {"a": ["b"]},
            "$schema": _DRAFT_07,
        }
    )
    with patch.object(
        host, "_build_transport", return_value=FastMCPTransport(_upstream_with_tool(tool))
    ):
        proxy = host.build_proxy({"command": "x", "name": "t", "normalize_schema_dialect": True})
    async with Client(proxy) as client:
        served = (await client.list_tools())[0]
    assert served.input_schema["$schema"] == _DRAFT_07
    assert served.input_schema["dependencies"] == {"a": ["b"]}


@pytest.mark.asyncio
async def test_normalize_schema_dialect_skips_ref_with_assertion_sibling():
    """draft-07 ignores every sibling of `$ref`; 2020-12 evaluates them. Relabeling would
    make the schema STRICTER — an argument the upstream tool previously accepted (the
    sibling `required` was silently ignored) could start failing validation post-proxy."""
    # Checked on the transform directly: a top-level schema with no `"type": "object"`
    # isn't a servable input schema under MCP SDK v2.
    schema = {"$ref": "#/$defs/Thing", "required": ["name"], "$schema": _DRAFT_07}
    assert host._ToolTransform._normalized_schema(schema) is schema


@pytest.mark.asyncio
async def test_normalize_schema_dialect_skips_nested_tuple_items():
    """The incompatible construct can be buried inside a property's own schema, not
    just at the top level — checked recursively so a top-level-clean schema with a
    nested tuple isn't waved through."""
    tool = _tool_with_schemas(
        parameters={
            "type": "object",
            "properties": {
                "pair": {"type": "array", "items": [{"type": "string"}, {"type": "string"}]}
            },
            "$schema": _DRAFT_07,
        }
    )
    with patch.object(
        host, "_build_transport", return_value=FastMCPTransport(_upstream_with_tool(tool))
    ):
        proxy = host.build_proxy({"command": "x", "name": "t", "normalize_schema_dialect": True})
    async with Client(proxy) as client:
        served = (await client.list_tools())[0]
    assert served.input_schema["$schema"] == _DRAFT_07


# (schema, expected, id) — one row per behaviour, so a regression names the exact case and
# the remaining cases still run.
_INCOMPATIBLE_CONSTRUCT_CASES = [
    ({"items": [{"type": "string"}]}, True, "tuple-form-items"),
    ({"dependencies": {"a": ["b"]}}, True, "dependencies"),
    # A single-schema `items` (the ordinary, dialect-portable list-validation shape) is fine.
    ({"items": {"type": "string"}}, False, "single-schema-items"),
    ({"type": "object", "properties": {}}, False, "plain-object"),
    ("not a schema", False, "not-a-dict"),
    # A PROPERTY NAMED "dependencies" is not the `dependencies` KEYWORD — `properties`' keys
    # are arbitrary names, never schema keywords (review on #124: a naive "recurse into every
    # dict value" walk mistook this for the incompatible construct).
    (
        {"type": "object", "properties": {"dependencies": {"type": "string"}}},
        False,
        "property-named-dependencies",
    ),
    # Same for a property literally named "items" holding an array-valued schema keyword one
    # level down inside ITS OWN `items` — a real nested tuple, correctly still caught.
    (
        {"properties": {"items": {"type": "array", "items": [{"type": "string"}]}}},
        True,
        "real-tuple-under-property-named-items",
    ),
    # Genuinely nested through a real schema position (`items`, a single sub-schema).
    ({"type": "array", "items": {"dependencies": {}}}, True, "nested-dependencies"),
    # `$ref` next to an ASSERTION sibling (`required`): draft-07 ignores the sibling and
    # validates only the reference; 2020-12 evaluates both — relabeling would make the schema
    # STRICTER than the upstream author intended (review on #124).
    ({"$ref": "#/$defs/Thing", "required": ["name"]}, True, "ref-with-assertion-sibling"),
    # A bare `$ref` (nothing else) has no sibling to change meaning.
    ({"$ref": "#/$defs/Thing"}, False, "bare-ref"),
    # `$ref` beside PURE ANNOTATIONS (no validation behavior in either dialect) is fine.
    (
        {"$ref": "#/$defs/Thing", "$schema": _DRAFT_07, "title": "Thing"},
        False,
        "ref-with-annotation-siblings",
    ),
    # A `definitions`/`$defs` CONTAINER beside `$ref` is not an assertion — it constrains
    # nothing about the instance, and the reference resolves to the same target either way.
    # The extremely common "$ref to a local definition" shape must still normalize (review
    # on #124: treating every unlisted keyword as an assertion wrongly skipped it).
    (
        {"$ref": "#/definitions/Thing", "definitions": {"Thing": {"type": "object"}}},
        False,
        "ref-with-definitions-container",
    ),
    (
        {"$ref": "#/$defs/Thing", "$defs": {"Thing": {"type": "object"}}},
        False,
        "ref-with-defs-container",
    ),
    # ...but a real incompatibility INSIDE that container is still caught, since the walk
    # recurses through `definitions`/`$defs` independently of the `$ref`-sibling rule.
    (
        {"$ref": "#/definitions/T", "definitions": {"T": {"items": [{"type": "string"}]}}},
        True,
        "incompatibility-inside-definitions",
    ),
    # `$id` beside `$ref`: draft-07 ignores the sibling, so the reference resolves against the
    # INHERITED base URI; 2020-12 honours it and resolves beneath `sub/` — the same `$ref` can
    # reach a DIFFERENT schema after the relabel (review on #124).
    ({"$id": "sub/", "$ref": "thing"}, True, "ref-with-id-sibling"),
    # A SUBSCHEMA `$id` alone is enough: 2019-09 redefined it from "change the base URI within
    # this document" to "declare an embedded, independent schema resource".
    ({"properties": {"inner": {"$id": "sub/", "type": "object"}}}, True, "nested-id"),
    # ...but a ROOT `$id` is plain resource identity, and means the same in both dialects.
    ({"$id": "https://example.test/tool", "type": "object"}, False, "root-id"),
    # An empty fragment is still allowed under 2020-12, so it's equally safe.
    ({"$id": "https://example.test/tool#", "type": "object"}, False, "root-id-empty-fragment"),
    # A NON-EMPTY fragment is draft-07's plain-name anchor form, which 2020-12 forbids on
    # `$id` (that role moved to `$anchor`) — relabeling would leave an `$id` the 2020-12
    # meta-schema rejects, so the strict client keeps refusing the tool with a different
    # complaint instead of accepting it (review on #124).
    (
        {"$id": "https://example.test/tool#thing", "type": "object"},
        True,
        "root-id-plain-name-anchor",
    ),
    ({"$id": "#thing", "type": "object"}, True, "root-id-bare-anchor"),
    # `$anchor`/`$dynamicAnchor` postdate draft-07, so it ignores them as unknown keywords —
    # their value is never syntax-checked and they name nothing. 2020-12 both constrains their
    # syntax AND lets them take part in reference resolution, so the relabel can turn a valid
    # draft-07 schema into an invalid 2020-12 one, or retarget a `$ref` (review on #124).
    ({"type": "object", "$anchor": "thing"}, True, "anchor"),
    ({"type": "object", "$anchor": "bad anchor"}, True, "anchor-invalid-under-2020-12"),
    ({"type": "object", "$dynamicAnchor": "meta"}, True, "dynamic-anchor"),
    ({"properties": {"inner": {"$anchor": "thing"}}}, True, "nested-anchor"),
    # `$recursiveRef`/`$recursiveAnchor` carry no EVALUATION behavior after the relabel —
    # 2020-12 superseded them — so a portable value normalizes rather than being refused.
    ({"type": "object", "$recursiveRef": "#"}, False, "recursive-ref-portable-value"),
    ({"type": "object", "$recursiveAnchor": "meta"}, False, "recursive-anchor-portable-value"),
    # ...but 2020-12's ROOT meta-schema still lists both as deprecated and constrains their
    # SHAPE, so a value that only passed because draft-07 treated the name as unknown turns
    # the schema meta-invalid once relabeled (review on #124).
    ({"type": "object", "$recursiveAnchor": True}, True, "recursive-anchor-non-string"),
    ({"type": "object", "$recursiveAnchor": "bad anchor"}, True, "recursive-anchor-bad-syntax"),
    ({"type": "object", "$recursiveRef": 7}, True, "recursive-ref-non-string"),
    # `$vocabulary` must be an object under 2020-12; draft-07 ignores it entirely.
    ({"type": "object", "$vocabulary": "custom"}, True, "vocabulary-string"),
    ({"type": "object", "$vocabulary": {}}, True, "vocabulary-object"),
    # `minContains`/`maxContains` have NO effect in 2020-12 without a sibling `contains`, and
    # draft-07 ignores them outright — so a bare, well-shaped bound is portable both ways.
    ({"type": "array", "minContains": 0}, False, "min-contains-without-contains"),
    ({"type": "array", "maxContains": 3}, False, "max-contains-without-contains"),
    # With `contains` present the relabel switches on a bound draft-07 ignored...
    (
        {"type": "array", "contains": {"type": "string"}, "minContains": 2},
        True,
        "min-contains-with-contains",
    ),
    (
        {"type": "array", "contains": {"type": "string"}, "maxContains": 2},
        True,
        "max-contains-with-contains",
    ),
    # ...and a value that would fail 2020-12 meta-validation is never portable.
    ({"type": "array", "minContains": "two"}, True, "min-contains-non-integer"),
    ({"type": "array", "minContains": -1}, True, "min-contains-negative"),
    ({"type": "array", "minContains": True}, True, "min-contains-bool"),
    ({"type": "array", "maxContains": -1}, True, "max-contains-negative"),
    # A post-draft-07 keyword's VALUE is never inspected by draft-07 (unknown keyword), so a
    # shape 2020-12 rejects is free until the relabel makes the name meaningful — at which
    # point the schema is meta-invalid and the client refuses it over that instead (#124).
    ({"type": "string", "contentSchema": 7}, True, "content-schema-scalar"),
    ({"type": "object", "$defs": "not-an-object"}, True, "defs-non-object"),
    ({"type": "object", "deprecated": "yes"}, True, "deprecated-non-boolean"),
    # ...and the portable forms of each still normalize.
    ({"type": "string", "contentSchema": True}, False, "content-schema-boolean"),
    ({"type": "object", "deprecated": True}, False, "deprecated-boolean"),
    # `definitions` is NOT in the value-shape table: draft-07 constrains it to an object too,
    # so a malformed one is equally invalid before and after — not a relabel-induced change.
    ({"type": "object", "definitions": "not-an-object"}, False, "definitions-non-object"),
    # A root `$id` with a SECOND `#` fails `meta/core`'s `^[^#]*#?$` just as a plain-name
    # anchor does — a hand-rolled "ends with #" check waved this one through (#124 review).
    ({"$id": "a#b#", "type": "object"}, True, "root-id-double-fragment"),
    # `format` beside `$ref` is portable for the same reason it isn't globally guarded:
    # 2020-12's default vocabulary makes it an annotation, so evaluating it as a sibling
    # changes no validation OUTCOME (#124 review).
    ({"$ref": "#/definitions/T", "format": "date-time"}, False, "ref-with-format-sibling"),
    (
        {"$ref": "#/definitions/T", "contentMediaType": "application/json"},
        False,
        "ref-with-content-annotation-sibling",
    ),
    # `additionalItems` is only meaningful in draft-07 beside a TUPLE-form `items`, which the
    # parent-node check already disqualifies outright — so in every branch this table can
    # reach, it's inert in both dialects and must not block normalization (#124 review).
    (
        {"items": {"type": "string"}, "additionalItems": {"dependencies": {"a": ["b"]}}},
        False,
        "additional-items-is-inert-beside-single-schema-items",
    ),
    # `additionalItems` is unrecognized under 2020-12 — absent from every 2020-12 meta-schema,
    # unlike `dependencies`/`$recursiveAnchor`/`$recursiveRef` — so it's exactly as inert
    # beside `$ref` there as draft-07's blanket sibling-ignoring makes it (#124 review).
    (
        {
            "$ref": "#/definitions/T",
            "additionalItems": False,
            "definitions": {"T": {"type": "array"}},
        },
        False,
        "ref-with-additional-items-sibling",
    ),
    # ...but a REAL assertion sibling alongside it still blocks, same as any other case.
    (
        {"$ref": "#/definitions/T", "additionalItems": False, "required": ["x"]},
        True,
        "ref-with-additional-items-and-real-assertion-siblings",
    ),
    # `dependencies` is the guard's flagship under-enforcement case ANYWHERE ELSE, but beside a
    # `$ref` draft-07 was already ignoring it along with every other sibling, so the relabel
    # drops no constraint that was live — and no 2020-12 vocabulary evaluates it either
    # (#124 review).
    (
        {
            "$ref": "#/definitions/T",
            "dependencies": {"a": ["b"]},
            "definitions": {"T": {"type": "object"}},
        },
        False,
        "ref-with-dependencies-sibling",
    ),
    # The exemption is `$ref`-only: the same node without one is the ordinary dropped-constraint
    # case, so the two must not collapse into each other.
    (
        {"dependencies": {"a": ["b"]}, "definitions": {"T": {"type": "object"}}},
        True,
        "dependencies-without-ref-still-blocks",
    ),
    # ...and the exemption does not extend to the members: 2020-12's root meta-schema constrains
    # a SCHEMA-valued member via `$dynamicRef: "#meta"`, so one that only meta-validates under
    # draft-07 would swap the client's complaint rather than clear it.
    (
        {
            "$ref": "#/definitions/T",
            "dependencies": {"a": {"deprecated": "yes"}},
            "definitions": {"T": {"type": "object"}},
        },
        True,
        "ref-with-dependencies-sibling-holding-a-non-portable-member",
    ),
    # A well-shaped schema-valued member is still fine, so the walk above isn't just rejecting
    # every schema-valued member out of hand.
    (
        {
            "$ref": "#/definitions/T",
            "dependencies": {"a": {"type": "string"}},
            "definitions": {"T": {"type": "object"}},
        },
        False,
        "ref-with-dependencies-sibling-holding-a-portable-member",
    ),
    # `$recursiveAnchor`/`$recursiveRef` carry no evaluation behavior under 2020-12 either, so
    # they're inert beside `$ref` for the same reason (#124 review).
    (
        {
            "$ref": "#/definitions/T",
            "$recursiveRef": "#",
            "definitions": {"T": {"type": "string"}},
        },
        False,
        "ref-with-recursive-ref-sibling",
    ),
    # Exempting them as siblings must NOT smuggle a malformed value past the shape check,
    # which runs on every node regardless of `$ref`.
    (
        {"$ref": "#/definitions/T", "$recursiveAnchor": True},
        True,
        "ref-with-malformed-recursive-anchor-sibling",
    ),
    # A `$ref` with clean siblings is not enough on its own — the REFERENCED schema might
    # carry an incompatibility this walk never inspected, since normally nothing but `$ref`
    # resolution makes an arbitrary JSON Pointer target load-bearing as a schema. Only
    # `#/$defs/...`/`#/definitions/...` targets are trusted, because those containers are
    # walked unconditionally regardless of whether anything references them; anything else —
    # here, a pointer at a sibling `default` value that happens to hold a schema — is left
    # under draft-07 rather than guessed at (#124 review).
    (
        {"$ref": "#/default", "default": {"dependencies": {"a": ["b"]}}},
        True,
        "ref-to-unwalked-position-with-hidden-incompatibility",
    ),
    # Same shape, but nothing hidden — still left alone, since the module can't tell the
    # difference without actually resolving the pointer, which it deliberately doesn't do.
    (
        {"$ref": "#/default", "default": {"type": "string"}},
        True,
        "ref-to-unwalked-position-even-when-harmless",
    ),
    # A bare `#` (whole-document self-reference) is likewise not on the trusted list, despite
    # being provably safe by construction (the walk already checked the root on its way here)
    # — the simpler, unconditional rule is preferred over relying on evaluation order.
    ({"$ref": "#"}, True, "bare-hash-self-reference"),
    # A pointer BELOW a walked member is aimed somewhere unexamined just as much as a
    # top-level one: the walk inspects `T` as a schema, which doesn't mean it descended into
    # every JSON value inside `T` — `T`'s own `default` is an annotation it has no reason to
    # enter. A prefix test would have waved this through (#124 review).
    (
        {
            "$ref": "#/definitions/T/default",
            "definitions": {"T": {"default": {"dependencies": {"a": ["b"]}}}},
        },
        True,
        "ref-below-a-walked-member",
    ),
    # The member itself is still trusted.
    (
        {"$ref": "#/$defs/T", "$defs": {"T": {"type": "string"}}},
        False,
        "ref-at-a-walked-member",
    ),
    # JSON Schema's `integer` is a MATHEMATICAL property, so a bound encoded as `0.0`/`1e0`
    # (a `float` after decoding) is meta-valid and must normalize (#124 review).
    ({"type": "array", "minContains": 0.0}, False, "min-contains-integral-float"),
    ({"type": "array", "maxContains": 1e0}, False, "max-contains-exponent-float"),
    # ...but a genuinely fractional or negative one still fails 2020-12 meta-validation.
    ({"type": "array", "minContains": 1.5}, True, "min-contains-fractional-float"),
    ({"type": "array", "minContains": -1.0}, True, "min-contains-negative-float"),
    # `$defs` MEMBERS must each be a schema under 2020-12; draft-07 doesn't know `$defs` at all,
    # so a scalar member is free there and only turns the schema meta-invalid on relabel. The
    # walk alone can't catch it — it descends into members and skips non-dicts (#124 review).
    ({"type": "object", "$defs": {"T": 7}}, True, "defs-member-scalar"),
    ({"type": "object", "$defs": {"T": {"type": "string"}}}, False, "defs-member-object"),
    # A boolean IS a schema, so it's a legal member.
    ({"type": "object", "$defs": {"T": True}}, False, "defs-member-boolean"),
    # `definitions` is the non-equivalent case: draft-07 constrains its members to schemas too,
    # so a malformed one is invalid either side of the relabel — not relabel-induced.
    ({"type": "object", "definitions": {"T": 7}}, False, "definitions-member-scalar"),
    # `contentSchema` postdates draft-07, so draft-07 never meta-validates its value as a
    # schema and 2020-12 does — a draft-07-only construct hiding in there would turn the
    # client's "unsupported dialect" error into an "invalid schema" one. Walked, so skipped.
    (
        {"type": "string", "contentSchema": {"items": [{"type": "string"}]}},
        True,
        "incompatibility-inside-contentSchema",
    ),
    # A portable `contentSchema` is not itself a reason to skip.
    (
        {"type": "string", "contentSchema": {"type": "object"}},
        False,
        "portable-contentSchema",
    ),
    # `format` is a DELIBERATE exclusion, not an oversight — see the rationale beside
    # `_POST_DRAFT_07_ASSERTION_KEYWORDS`. draft-07 never guaranteed format-as-assertion (its
    # own spec makes it optional and opt-outable), so the relabel drops nothing the declared
    # dialect promised, and guarding it would refuse most real TypeScript-SDK tool schemas —
    # the very tools #123 is about. Pinned so the trade-off can't be reversed by accident.
    ({"type": "string", "format": "email"}, False, "format-is-deliberately-allowed"),
]

# Every post-draft-07 ASSERTION keyword, at the root and nested under a `properties` value.
# draft-07 ignores what it doesn't recognize, so these assert nothing under the declared
# dialect; the relabel switches them on and can start rejecting arguments the upstream tool
# accepted (successive review rounds on #124 surfaced these one at a time — the guard now
# catalogues the whole class, and this table pins every member of it).
_POST_DRAFT_07_SAMPLE_VALUES = {
    "unevaluatedProperties": False,
    "unevaluatedItems": False,
    "dependentRequired": {"credit_card": ["billing_address"]},
    "dependentSchemas": {"credit_card": {"type": "object"}},
    "prefixItems": [{"type": "string"}],
    "$dynamicRef": "#meta",
}
for _kw, _value in _POST_DRAFT_07_SAMPLE_VALUES.items():
    _INCOMPATIBLE_CONSTRUCT_CASES.append(({"type": "object", _kw: _value}, True, f"root-{_kw}"))
    _INCOMPATIBLE_CONSTRUCT_CASES.append(
        ({"properties": {"inner": {_kw: _value}}}, True, f"nested-{_kw}")
    )


# One nested case per declared sub-schema position, so a typo in any recursion table fails the
# suite instead of silently disabling that path (#124 review). `items` is excluded because its
# list form IS the construct and its single-schema form is covered above; the keywords that are
# also in the assertion class are excluded because presence alone already decides them, so a
# nested case would pass without exercising the recursion at all.
_NESTED_INCOMPATIBILITY = {"dependencies": {"a": ["b"]}}
for _kw in host._SCHEMA_KEYWORDS:
    if _kw == "items" or _kw in host._POST_DRAFT_07_ASSERTION_KEYWORDS:
        continue
    _INCOMPATIBLE_CONSTRUCT_CASES.append(
        ({_kw: _NESTED_INCOMPATIBILITY}, True, f"nested-under-{_kw}")
    )
_INCOMPATIBLE_CONSTRUCT_CASES.extend(
    ({_kw: [_NESTED_INCOMPATIBILITY]}, True, f"nested-under-{_kw}")
    for _kw in host._SCHEMA_LIST_KEYWORDS
)
_INCOMPATIBLE_CONSTRUCT_CASES.extend(
    ({_kw: {"x": _NESTED_INCOMPATIBILITY}}, True, f"nested-under-{_kw}")
    for _kw in host._SCHEMA_NAME_MAP_KEYWORDS
)


def test_post_draft07_keyword_table_is_fully_exercised():
    """The sample-value table above must cover every keyword the guard catalogues — adding a
    keyword to `_POST_DRAFT_07_ASSERTION_KEYWORDS` without a case here would ship untested."""
    assert set(_POST_DRAFT_07_SAMPLE_VALUES) == set(host._POST_DRAFT_07_ASSERTION_KEYWORDS)


def test_deeply_nested_schema_does_not_blow_the_stack():
    """An upstream is untrusted input. A schema nested past `_MAX_SCHEMA_DEPTH` decodes as JSON
    long before this walk would exhaust the interpreter stack, so without a bound one
    pathological tool would take `tools/list` down for the whole server once the toggle is on
    (#124 review). The bound answers "incompatible" — the same safe answer every other
    can't-clear-it case gets — instead of raising."""
    deep: dict = {"type": "object"}
    for _ in range(5_000):
        deep = {"not": deep}
    assert host._has_incompatible_draft07_construct(deep) is True
    # And the schema is therefore left under its original dialect rather than crashing.
    schema = {"$schema": _DRAFT_07, **deep}
    assert host._ToolTransform._normalized_schema(schema) is schema


def test_shallow_nesting_is_unaffected_by_the_depth_bound():
    """The bound must not turn ordinary nesting into a false positive."""
    nested: dict = {"type": "string"}
    for _ in range(10):
        nested = {"properties": {"inner": nested}}
    assert host._has_incompatible_draft07_construct(nested) is False


def test_every_value_shape_keyword_is_exercised():
    """Same guarantee for `_POST_DRAFT_07_VALUE_SHAPES`: every keyword whose value the guard
    meta-validates must appear in a REJECTING case above, so extending the table can't ship
    untested. Presence alone isn't enough — a keyword that only ever appears in a portable
    case never exercises its predicate's negative branch (review on #124: `maxContains`
    appeared only in portable cases, leaving its own rejection paths unverified)."""
    rejected = {
        key
        for schema, expected, _id in _INCOMPATIBLE_CONSTRUCT_CASES
        if expected and isinstance(schema, dict)
        for key in schema
    }
    assert set(host._POST_DRAFT_07_VALUE_SHAPES) <= rejected


@pytest.mark.parametrize(
    ("schema", "expected"),
    [pytest.param(s, e, id=i) for s, e, i in _INCOMPATIBLE_CONSTRUCT_CASES],
)
def test_has_incompatible_draft07_construct(schema, expected):
    assert host._has_incompatible_draft07_construct(schema) is expected


def test_normalized_schema_only_touches_draft07():
    """draft-04's boolean-form `exclusiveMinimum` (superseded by draft-06's numeric form,
    which draft-07 keeps) is a real, different incompatibility this module doesn't
    catalogue — review on #124. Left untouched: normalization is scoped to draft-07 only,
    not "anything that isn't already 2020-12"."""
    draft04 = {
        "$schema": "http://json-schema.org/draft-04/schema#",
        "minimum": 0,
        "exclusiveMinimum": True,
    }
    assert host._ToolTransform._normalized_schema(draft04) is draft04
    # An unrecognized/custom dialect URI is likewise left alone.
    custom = {"$schema": "https://example.test/my-dialect", "type": "object"}
    assert host._ToolTransform._normalized_schema(custom) is custom


@pytest.mark.parametrize("uri", sorted(host._DRAFT_07_SCHEMA_URIS))
def test_normalized_schema_accepts_every_draft07_spelling(uri):
    """The set exists to tolerate generator variation (http vs https, with vs without the
    trailing `#` fragment). Each spelling must normalize, or the tolerance is fiction — only
    one of the four was exercised before (review on #124)."""
    schema = {"$schema": uri, "type": "object", "properties": {}}
    assert (
        host._ToolTransform._normalized_schema(schema)["$schema"] == host._SCHEMA_DIALECT_2020_12
    )


def test_normalized_schema_tolerates_a_non_string_dialect():
    """An untrusted upstream can advertise a malformed `$schema` (list, dict, number). A
    set-membership test against those raises `TypeError: unhashable type`, which would take
    `tools/list` down for the whole server — turning an opt-in compatibility toggle into an
    outage, where the default-off path merely passes the malformed schema through for the
    client to reject (review on #124). An unrecognized SHAPE is treated like an unrecognized
    STRING: left exactly as declared."""
    for bad in ({"$schema": ["draft-07"]}, {"$schema": {"uri": "x"}}, {"$schema": 7}):
        assert host._ToolTransform._normalized_schema(bad) is bad


# --- server-initiated requests over a shared stdio child (issue #143) ---------
#
# The bridge keeps ONE stdio child per server, shared by every front-end client, and that
# child's session receive loop keeps the ContextVars of whichever request first connected
# it. A request the child sends back (roots/list, sampling, elicitation) — and the log and
# progress notifications it emits — used to resolve to that first caller, whoever is
# actually calling now. These tests drive a real stdio child that asks its client things
# mid-call (tests/server_requests_stdio_fixture.py).

_ASKER_FIXTURE = str(Path(__file__).with_name("server_requests_stdio_fixture.py"))


def _asker_proxy(serialize: bool = False, **extra):
    """A bridge proxy over a real stdio child that sends requests back to its client.
    Returns the proxy and its kept-alive transport (the caller disconnects it)."""
    spec = {"command": sys.executable, "args": [_ASKER_FIXTURE], "name": "asker", **extra}
    if serialize:
        spec["serialize_client_requests"] = True
    transport = host._build_transport(spec)
    with patch.object(host, "_build_transport", return_value=transport):
        return host.build_proxy(spec), transport


async def _ask(client: Client, method: str, **args) -> dict:
    result = await client.call_tool_mcp("ask", {"method": method, **args})
    return json.loads(result.content[0].text)


async def _history(client: Client) -> list[dict]:
    result = await client.call_tool_mcp("history", {})
    return json.loads(result.content[0].text)


def _root_uris(outcome: dict) -> list[str]:
    return [r["uri"] for r in outcome["result"]["roots"]]


async def _sample_reply(messages, params, context):
    return "sampled"


async def _elicit_reply(message, response_type, params, context):
    return {"name": "alice"}


@pytest.mark.asyncio
async def test_default_stdio_never_forwards_roots_to_any_client():
    """Default (no serialization): a shared stdio child's ``roots/list`` reaches no
    front-end client at all — each caller's tool sees ``[]``, and in particular nobody
    sees the roots of the client that happened to connect the child first."""
    proxy, transport = _asker_proxy()
    try:
        async with (
            Client(proxy, roots=["file:///alice"]) as alice,
            Client(proxy, roots=["file:///bob"]) as bob,
        ):
            assert _root_uris(await _ask(alice, "roots/list")) == []
            assert _root_uris(await _ask(bob, "roots/list")) == []
            both = await asyncio.gather(_ask(alice, "roots/list"), _ask(bob, "roots/list"))
            assert [_root_uris(o) for o in both] == [[], []]
    finally:
        await transport.disconnect()


async def _advertised(client: Client) -> set[str]:
    result = await client.call_tool_mcp("client_capabilities", {})
    return set(json.loads(result.content[0].text))


@pytest.mark.asyncio
async def test_default_stdio_declines_sampling_and_elicitation():
    """Default: sampling and elicitation aren't advertised to the child (so a well-behaved
    server takes its no-capability fallback), and one that asks anyway is declined —
    promptly, not by hanging, and without ever reaching a client's handler."""
    sampled = AsyncMock(side_effect=_sample_reply)
    elicited = AsyncMock(side_effect=_elicit_reply)
    proxy, transport = _asker_proxy()
    try:
        async with Client(proxy, sampling_handler=sampled, elicitation_handler=elicited) as c:
            with anyio.fail_after(10):
                sampling = await _ask(c, "sampling/createMessage")
                elicitation = await _ask(c, "elicitation/create")
                advertised = await _advertised(c)
    finally:
        await transport.disconnect()
    for outcome in (sampling, elicitation):
        assert "result" not in outcome and outcome["error"]["message"]
    sampled.assert_not_called()
    elicited.assert_not_called()
    assert "sampling" not in advertised and "elicitation" not in advertised
    assert "roots" in advertised  # answered with [], which is harmless to advertise


@pytest.mark.asyncio
async def test_default_stdio_keeps_upstream_logs_off_the_wire(caplog):
    """Default: the child's log notifications go to the bridge's own log, not to a
    client — least of all to one that isn't even the caller."""
    alice_logs, bob_logs = [], []

    async def to(sink):
        async def handler(message):
            sink.append(message)

        return handler

    proxy, transport = _asker_proxy()
    caplog.set_level("INFO", logger="mcpelevator.bridge.upstream")
    try:
        async with (
            Client(proxy, log_handler=await to(alice_logs)) as alice,
            Client(proxy, log_handler=await to(bob_logs)) as bob,
        ):
            await _ask(alice, "roots/list")
            await _ask(bob, "roots/list")
    finally:
        await transport.disconnect()
    assert alice_logs == [] and bob_logs == []
    assert "asking roots/list" in caplog.text


@pytest.mark.asyncio
async def test_stdio_progress_reaches_only_the_calling_request():
    """Progress carries the upstream request's own token, so it CAN be tied to the call
    that caused it — and must be, rather than going wherever the first caller was."""
    alice_progress, bob_progress = [], []

    def recorder(sink):
        async def handler(progress, total, message):
            sink.append((progress, total))

        return handler

    proxy, transport = _asker_proxy()
    try:
        async with Client(proxy) as alice, Client(proxy) as bob:
            await alice.call_tool_mcp("history", {})  # alice connects the child first
            await bob.call_tool_mcp(
                "ask", {"method": "roots/list"}, progress_handler=recorder(bob_progress)
            )
            await alice.call_tool_mcp(
                "ask", {"method": "roots/list"}, progress_handler=recorder(alice_progress)
            )
    finally:
        await transport.disconnect()
    assert bob_progress == [(1, 2)]
    assert alice_progress == [(1, 2)]


@pytest.mark.asyncio
async def test_serialized_stdio_routes_each_server_request_to_its_caller():
    """Opt-in: concurrent callers each see only their OWN roots, a caller without the
    roots capability gets ``[]``, and the child only ever has one call in flight."""
    proxy, transport = _asker_proxy(serialize=True)
    try:
        async with (
            Client(proxy, mode="legacy", roots=["file:///alice"]) as alice,
            Client(proxy, mode="legacy", roots=["file:///bob"]) as bob,
            Client(proxy, mode="legacy") as nobody,
        ):
            calls = [c for _ in range(3) for c in (alice, bob, nobody)]
            outcomes = await asyncio.gather(*(_ask(c, "roots/list") for c in calls))
            peak = (await alice.call_tool_mcp("max_inflight", {})).content[0].text
    finally:
        await transport.disconnect()
    expected = {alice: ["file:///alice"], bob: ["file:///bob"], nobody: []}
    assert [_root_uris(o) for o in outcomes] == [expected[c] for c in calls]
    assert peak == "1"


@pytest.mark.asyncio
async def test_serialized_stdio_forwards_sampling_only_to_a_capable_caller():
    """Opt-in: sampling and elicitation reach the calling client when it declares the
    capability, and are declined (not hung, not sent elsewhere) when it doesn't."""
    sampled = AsyncMock(side_effect=_sample_reply)
    elicited = AsyncMock(side_effect=_elicit_reply)
    proxy, transport = _asker_proxy(serialize=True)
    try:
        async with (
            Client(proxy, mode="legacy", sampling_handler=sampled, elicitation_handler=elicited) as capable,
            Client(proxy, mode="legacy") as plain,
        ):
            with anyio.fail_after(10):
                sampling = await _ask(capable, "sampling/createMessage")
                elicitation = await _ask(capable, "elicitation/create")
                refused = await _ask(plain, "sampling/createMessage")
                refused_elicit = await _ask(plain, "elicitation/create")
                advertised = await _advertised(plain)
    finally:
        await transport.disconnect()
    assert sampling["result"]["content"]["text"] == "sampled"
    assert elicitation["result"] == {"action": "accept", "content": {"name": "alice"}}
    assert {"roots", "sampling", "elicitation"} <= advertised
    assert sampled.await_count == 1 and elicited.await_count == 1
    assert "sampling" in refused["error"]["message"]
    assert "elicitation" in refused_elicit["error"]["message"]


@pytest.mark.asyncio
async def test_serialized_stdio_refuses_unsolicited_server_requests(tmp_path):
    """Opt-in: a request the child sends while NO call is in flight belongs to nobody —
    roots come back empty and sampling is declined, even with a capable client connected."""
    sampled = AsyncMock(side_effect=_sample_reply)
    proxy, transport = _asker_proxy(serialize=True)
    # Note each request the routing decides, so the test makes no call (which would fill
    # the caller slot) until the child's request has been answered.
    routing, answered = transport.routing, []
    for name in ("_list_roots", "_sampling"):
        async def spy(*args, _real=getattr(routing, name), **kwargs):
            try:
                return await _real(*args, **kwargs)
            finally:
                answered.append(_real.__name__)
        setattr(routing, name, spy)
    try:
        async with Client(proxy, mode="legacy", roots=["file:///alice"], sampling_handler=sampled) as alice:
            with anyio.fail_after(10):
                for n, method in enumerate(("roots/list", "sampling/createMessage"), 1):
                    trigger = tmp_path / f"fire-{n}"
                    await alice.call_tool_mcp("arm", {"method": method, "trigger": str(trigger)})
                    trigger.touch()  # the arm call has returned, so none is in flight
                    while len(answered) < n:
                        await asyncio.sleep(0.02)
                while len(history := await _history(alice)) < 2:
                    await asyncio.sleep(0.05)
    finally:
        await transport.disconnect()
    by_outcome = {("result" in h): h for h in history}
    assert by_outcome[True] == {"kind": "unsolicited", "result": {"roots": []}}
    assert "serialize_client_requests" in by_outcome[False]["error"]["message"]
    sampled.assert_not_called()


# --- the same routing for a caller on the sessionless 2026-07-28 protocol --------------
#
# A modern client has no back-channel, so the bridge can't push the child's requests to
# it. Instead it RETURNS them (InputRequiredResult) and the client retries with answers,
# while the child's call stays parked (host._Turn). fastmcp's Client drives those rounds
# itself, so these callers look like ordinary clients; the raw-session tests below play a
# client that misbehaves.


@pytest.mark.asyncio
async def test_serialized_stdio_routes_each_server_request_to_its_modern_caller():
    """Concurrent modern callers each get only their OWN roots, a caller without the roots
    capability gets ``[]``, and the child still only ever has one call in flight."""
    proxy, transport = _asker_proxy(serialize=True)
    try:
        async with (
            Client(proxy, roots=["file:///alice"]) as alice,
            Client(proxy, roots=["file:///bob"]) as bob,
            Client(proxy) as nobody,
        ):
            assert alice.protocol_version in host.MODERN_PROTOCOL_VERSIONS
            calls = [c for _ in range(3) for c in (alice, bob, nobody)]
            with anyio.fail_after(20):
                outcomes = await asyncio.gather(*(_ask(c, "roots/list") for c in calls))
            peak = (await alice.call_tool_mcp("max_inflight", {})).content[0].text
            routing = transport.routing
            assert not routing.lock.locked() and routing.caller is None
            assert routing.turn is None and routing.parked == {}
    finally:
        await transport.disconnect()
    expected = {alice: ["file:///alice"], bob: ["file:///bob"], nobody: []}
    assert [_root_uris(o) for o in outcomes] == [expected[c] for c in calls]
    assert peak == "1"


@pytest.mark.asyncio
async def test_serialized_stdio_forwards_sampling_only_to_a_capable_modern_caller():
    """Sampling and elicitation round-trip to a modern caller that declares them, and are
    declined for one that doesn't."""
    sampled = AsyncMock(side_effect=_sample_reply)
    elicited = AsyncMock(side_effect=_elicit_reply)
    proxy, transport = _asker_proxy(serialize=True)
    try:
        async with (
            Client(proxy, sampling_handler=sampled, elicitation_handler=elicited) as capable,
            Client(proxy) as plain,
        ):
            with anyio.fail_after(10):
                sampling = await _ask(capable, "sampling/createMessage")
                elicitation = await _ask(capable, "elicitation/create")
                refused = await _ask(plain, "sampling/createMessage")
                refused_elicit = await _ask(plain, "elicitation/create")
    finally:
        await transport.disconnect()
    assert sampling["result"]["content"]["text"] == "sampled"
    assert elicitation["result"] == {"action": "accept", "content": {"name": "alice"}}
    assert sampled.await_count == 1 and elicited.await_count == 1
    assert "sampling" in refused["error"]["message"]
    assert "elicitation" in refused_elicit["error"]["message"]


async def _first_leg(client: Client, method: str):
    """Start ``ask`` as a raw modern call and return the InputRequiredResult it ends with,
    without the client driving the retry."""
    from mcp.types import InputRequiredResult

    result = await client.session.call_tool(
        "ask", {"method": method}, allow_input_required=True
    )
    assert isinstance(result, InputRequiredResult)
    (key, request), = result.input_requests.items()
    assert request.method == method
    return result, key


@pytest.mark.asyncio
async def test_modern_caller_that_never_retries_frees_the_child():
    """A modern caller that's asked something and never comes back can't hold the child
    forever: past the parked-turn bound its request is refused, the call finishes, and the
    next caller is served (with its own roots, not the one that left)."""
    proxy, transport = _asker_proxy(serialize=True)
    try:
        with patch.object(host, "_PARKED_TURN_TTL_S", 0.3):
            async with (
                Client(proxy, roots=["file:///alice"]) as alice,
                Client(proxy, roots=["file:///bob"]) as bob,
            ):
                await _first_leg(alice, "roots/list")  # ...and alice never retries
                with anyio.fail_after(5):
                    assert _root_uris(await _ask(bob, "roots/list")) == ["file:///bob"]
                history = await _history(bob)
                assert transport.routing.parked == {}
    finally:
        await transport.disconnect()
    assert [_root_uris(h) for h in history] == [[], ["file:///bob"]]


@pytest.mark.asyncio
async def test_modern_answer_of_the_wrong_kind_is_not_handed_to_the_child():
    """The client's answers are untrusted input bound for the child: one that doesn't
    answer what was asked (here, roots for an elicitation) is refused instead of passed on,
    and a retry whose turn has ended is refused too."""
    from mcp.types import ListRootsResult

    proxy, transport = _asker_proxy(serialize=True)
    try:
        async with Client(proxy, elicitation_handler=AsyncMock(side_effect=_elicit_reply)) as c:
            first, key = await _first_leg(c, "elicitation/create")
            retry = dict(
                name="ask",
                arguments={"method": "elicitation/create"},
                allow_input_required=True,
                input_responses={key: ListRootsResult(roots=[])},
                request_state=first.request_state,
            )
            with anyio.fail_after(5):
                outcome = json.loads((await c.session.call_tool(**retry)).content[0].text)
                stale = await c.session.call_tool(**retry)  # the same state, once more
    finally:
        await transport.disconnect()
    assert "no valid answer to elicitation/create" in outcome["error"]["message"]
    assert stale.is_error and "has ended" in stale.content[0].text


@pytest.mark.asyncio
async def test_serialized_stdio_reaches_a_modern_caller_from_resources_and_prompts():
    """Reading a resource or getting a prompt can make the child ask too, and a modern
    caller is asked for those the same way as for a tool call."""
    proxy, transport = _asker_proxy(serialize=True)
    try:
        async with Client(proxy, roots=["file:///alice"]) as alice:
            with anyio.fail_after(10):
                resource = await alice.read_resource("ask://roots")
                prompt = await alice.get_prompt("ask")
    finally:
        await transport.disconnect()
    assert _root_uris(json.loads(resource[0].text)) == ["file:///alice"]
    assert _root_uris(json.loads(prompt.messages[0].content.text)) == ["file:///alice"]


@pytest.mark.asyncio
async def test_stdio_progress_and_logs_reach_a_modern_caller():
    """Progress and log lines from the child reach the modern caller's call, the same as
    for a handshake-era caller."""
    progress, logs = [], []

    async def on_progress(value, total, message):
        progress.append((value, total))

    async def on_log(message):
        logs.append(message.data)

    proxy, transport = _asker_proxy(serialize=True)
    try:
        async with Client(proxy, roots=["file:///alice"], log_handler=on_log) as alice:
            with anyio.fail_after(10):
                await alice.call_tool_mcp(
                    "ask", {"method": "roots/list"}, progress_handler=on_progress
                )
    finally:
        await transport.disconnect()
    assert progress == [(1, 2)]
    assert any("asking roots/list" in str(data) for data in logs)


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.asyncio
async def test_remote_upstream_requests_reach_the_caller_on_either_protocol(
    mode, pushing_upstream_url
):
    """A remote upstream's roots and elicitation requests reach the caller whichever
    protocol it speaks: pushed on to a handshake-era caller, returned to a modern one."""
    proxy = host.build_proxy(
        {"command": pushing_upstream_url, "name": "remote", "transport": "streamable-http"}
    )
    elicited = AsyncMock(side_effect=_elicit_reply)
    async with Client(
        proxy, mode=mode, roots=["file:///alice"], elicitation_handler=elicited
    ) as client:
        assert (client.protocol_version in host.MODERN_PROTOCOL_VERSIONS) is (mode == "auto")
        with anyio.fail_after(10):
            where = await client.call_tool("where", {})
            confirm = await client.call_tool("confirm", {})
    assert json.loads(where.content[0].text) == ["file:///alice"]
    assert confirm.content[0].text == "accept:alice"
    assert elicited.await_count == 1


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.asyncio
async def test_remote_upstream_progress_after_a_round_trip_reaches_the_caller(
    mode, pushing_upstream_url
):
    """Progress a remote upstream reports after asking the caller something reaches the
    caller's live leg on either protocol."""
    proxy = host.build_proxy(
        {"command": pushing_upstream_url, "name": "remote", "transport": "streamable-http"}
    )
    progress = []

    async def on_progress(value, total, message):
        progress.append((value, total))

    async with Client(proxy, mode=mode, roots=["file:///alice"]) as client:
        with anyio.fail_after(10):
            result = await client.call_tool_mcp(
                "roots_then_progress", {}, progress_handler=on_progress
            )
    assert json.loads(result.content[0].text) == ["file:///alice"]
    assert progress == [(1, 2)]


@pytest.mark.asyncio
async def test_parked_turn_logs_go_to_the_bridge_log_not_nowhere(caplog):
    """While a modern caller's turn waits for its retry there's no leg to send the
    upstream's log lines to, so they land in the server's log instead of being dropped."""
    from mcp.types import LoggingMessageNotificationParams

    turn = host._Turn({}, None, lambda: asyncio.sleep(10))
    try:
        turn.state = "parked"
        caplog.set_level("INFO", logger="mcpelevator.bridge.upstream")
        await turn.log(LoggingMessageNotificationParams(level="info", logger="up", data="hello"))
    finally:
        turn.run.cancel()
    assert "[up] hello" in caplog.text


@pytest.mark.asyncio
async def test_remote_upstream_resource_and_prompt_requests_reach_a_modern_caller(
    pushing_upstream_url,
):
    """A remote upstream that asks for roots while a resource is read or a prompt is
    rendered reaches a modern caller too, not only from a tool call."""
    proxy = host.build_proxy(
        {"command": pushing_upstream_url, "name": "remote", "transport": "streamable-http"}
    )
    async with Client(proxy, roots=["file:///alice"]) as client:
        with anyio.fail_after(10):
            resource = await client.read_resource("push://roots")
            prompt = await client.get_prompt("roots_prompt")
    assert json.loads(resource[0].text) == ["file:///alice"]
    assert json.loads(prompt.messages[0].content.text) == ["file:///alice"]


@pytest.mark.asyncio
async def test_turn_leg_waits_through_a_wakeup_whose_request_was_withdrawn():
    """The upstream can withdraw a request (cancel it) after it woke the leg. Nothing is
    left to ask then, so the leg keeps waiting instead of returning an
    InputRequiredResult that asks for nothing."""
    done = asyncio.get_running_loop().create_future()
    turn = host._Turn({}, None, lambda: done)
    turn.asked.set()  # woken, with no request left pending
    leg = asyncio.ensure_future(turn.leg(lambda result: result))
    await asyncio.sleep(0.05)
    assert not leg.done()
    done.set_result("the result")
    assert await asyncio.wait_for(leg, 1) == "the result"


@pytest.mark.asyncio
async def test_turn_past_the_parked_cap_refuses_the_request_and_carries_on():
    """A parked turn outlives its connection, so their number is capped: past it, the
    upstream's request is refused and the call goes on without the input."""
    from mcp.types import ErrorData, ListRootsRequest

    loop = asyncio.get_running_loop()
    done = loop.create_future()
    turn = host._Turn({}, None, lambda: done)
    answer = loop.create_future()
    turn.pending["roots/list#0"] = (ListRootsRequest(), answer)
    turn.asked.set()
    with patch.object(host, "_MAX_PARKED_TURNS", 0):
        leg = asyncio.ensure_future(turn.leg(lambda result: result))
        refusal = await asyncio.wait_for(answer, 1)
        assert isinstance(refusal, ErrorData) and "too many" in refusal.message
        assert not leg.done() and turn.parked == {}
        done.set_result("the result")
        assert await asyncio.wait_for(leg, 1) == "the result"


@pytest.mark.asyncio
async def test_turn_refuses_requests_past_the_pending_cap():
    """The SDK runs each of the upstream's requests as its own task, so one call can
    send many before any is answered; past the cap, a request is refused at once
    instead of piling up."""
    from mcp.types import ErrorData, ListRootsRequest

    done = asyncio.get_running_loop().create_future()
    turn = host._Turn({}, None, lambda: done)
    try:
        with patch.object(host, "_MAX_PENDING_PER_TURN", 0), patch.object(
            host, "_acting_as"
        ) as acting:
            acting.return_value.__enter__.return_value.session.check_client_capability.return_value = True
            turn.caller = ("rc", None)
            refusal = await asyncio.wait_for(turn.ask(ListRootsRequest()), 1)
        assert isinstance(refusal, ErrorData) and "too many" in refusal.message
        assert turn.pending == {}
    finally:
        turn.run.cancel()


async def _cancel_server_side(client: Client, call) -> None:
    """Start ``call`` on ``client`` and return once the SERVER has cancelled it — the way
    a real client abandons a request (``notifications/cancelled``), not just a local
    cancel that leaves the bridge still working on it."""
    # MCP SDK v2 mints ids in the session's dispatcher; the call's id is the one that
    # appears in its pending table once the call is on the wire.
    pending = client.session._dispatcher._pending
    before = set(pending)
    task = asyncio.create_task(call)
    await asyncio.sleep(0.15)
    (request_id,) = set(pending) - before
    await client.cancel(request_id)
    with anyio.move_on_after(5):
        with pytest.raises(Exception):
            await task
    task.cancel()


@pytest.mark.asyncio
async def test_serialized_stdio_request_cancelled_in_the_queue_frees_its_place():
    """Opt-in: a request cancelled while it waits its turn never reaches the child, and
    leaves neither the lock held nor its context in the caller slot."""
    proxy, transport = _asker_proxy(serialize=True)
    try:
        async with (
            Client(proxy, mode="legacy", roots=["file:///alice"]) as alice,
            Client(proxy, mode="legacy", roots=["file:///bob"]) as bob,
            Client(proxy, mode="legacy", roots=["file:///carol"]) as carol,
        ):
            first = asyncio.create_task(_ask(alice, "roots/list", delay=0.6))
            await asyncio.sleep(0.05)
            await _cancel_server_side(bob, bob.call_tool_mcp("ask", {"method": "roots/list"}))
            assert _root_uris(await first) == ["file:///alice"]
            with anyio.fail_after(5):
                assert _root_uris(await _ask(carol, "roots/list")) == ["file:///carol"]
            history = await _history(alice)
            routing = transport.routing
            assert not routing.lock.locked() and routing.caller is None
    finally:
        await transport.disconnect()
    assert [_root_uris(h) for h in history] == [["file:///alice"], ["file:///carol"]]


@pytest.mark.asyncio
async def test_serialized_stdio_request_cancelled_mid_call_reaches_no_one():
    """Opt-in: a caller that abandons a call the child is still working on releases its
    slot at once — the child's late ``roots/list`` for that call goes to nobody — but the
    child stays reserved until it answers, so the next caller's roots can't be handed to
    the abandoned call either."""
    proxy, transport = _asker_proxy(serialize=True)
    try:
        async with (
            Client(proxy, mode="legacy", roots=["file:///alice"]) as alice,
            Client(proxy, mode="legacy", roots=["file:///bob"]) as bob,
        ):
            await _history(alice)  # alice connects the child first
            await _cancel_server_side(
                alice, alice.call_tool_mcp("ask", {"method": "roots/list", "delay": 0.5})
            )
            with anyio.fail_after(5):
                assert _root_uris(await _ask(bob, "roots/list")) == ["file:///bob"]
            history = await _history(bob)
    finally:
        await transport.disconnect()
    assert [_root_uris(h) for h in history] == [[], ["file:///bob"]]


@pytest.mark.asyncio
async def test_serialized_stdio_call_abandoned_past_the_drain_bound_frees_the_child():
    """Opt-in: a cancelled call the child is slow to finish (or never finishes) can't
    queue every later request behind it — past the drain bound the turn is released.
    Until the abandoned call finishes, though, no server request is forwarded to anyone,
    since nothing says whether it's the abandoned call's or the new caller's."""
    proxy, transport = _asker_proxy(serialize=True)
    try:
        with patch.object(host, "_CANCELLED_CALL_DRAIN_S", 0.2):
            async with (
                Client(proxy, mode="legacy", roots=["file:///alice"]) as alice,
                Client(proxy, mode="legacy", roots=["file:///bob"]) as bob,
            ):
                await _history(alice)  # alice connects the child first
                # The child asks for alice's call at ~0.8s — after her cancel (~0.15s) and the
                # drain bound, so while bob's own call (asking at ~1.4s) holds the turn.
                await _cancel_server_side(
                    alice, alice.call_tool_mcp("ask", {"method": "roots/list", "delay": 0.8})
                )
                with anyio.fail_after(3):  # not queued behind alice's call
                    bob_roots = _root_uris(await _ask(bob, "roots/list", delay=1.0))
                history = await _history(bob)
                abandoned = set(transport.routing.abandoned)
    finally:
        await transport.disconnect()
    # alice's late request reached nobody — least of all bob, who held the turn — and
    # once her call finished, bob's own request was his again.
    assert [_root_uris(h) for h in history] == [[], ["file:///bob"]]
    assert bob_roots == ["file:///bob"]
    assert abandoned == set()


@pytest.mark.asyncio
async def test_serialized_stdio_rest_surface_is_serialized_too():
    """The REST surface lists and calls through in-memory clients against the same
    proxy, so its requests take their turn like any MCP request (no deadlock), and its
    roots-less in-memory client gets ``[]``."""
    proxy, transport = _asker_proxy(serialize=True)
    try:
        routes = host.build_rest_routes(proxy, {"name": "asker"})
        call = next(r for r in routes if r.path == "/rest/{tool}")
        request = MagicMock()
        request.path_params = {"tool": "ask"}
        request.body = AsyncMock(return_value=b'{"method": "roots/list"}')
        with anyio.fail_after(10):
            responses = await asyncio.gather(
                *(call.endpoint(request) for _ in range(3)), asyncio.sleep(0)
            )
        request.path_params = {"tool": "max_inflight"}
        request.body = AsyncMock(return_value=b"")
        peak = json.loads((await call.endpoint(request)).body)["content"][0]["text"]
    finally:
        await transport.disconnect()
    for response in responses[:3]:
        envelope = json.loads(response.body)
        assert json.loads(envelope["content"][0]["text"]) == {"result": {"roots": []}}
    assert peak == "1"


def test_serialize_flag_is_ignored_for_remote_transports():
    """Remote upstreams open a session per request, so they never had the bug: the flag
    adds no request lock to them, and their roots keep the per-request path."""
    transport = host.StreamableHttpTransport(url="https://up.example/mcp")
    spec = {"name": "remote", "transport": "streamable-http", "serialize_client_requests": True}
    with patch.object(host, "_build_transport", return_value=transport):
        proxy = host.build_proxy(spec)
    assert not any(isinstance(m, host._SerializeClientRequests) for m in proxy.middleware)


def test_serialize_flag_installs_the_request_lock_for_stdio():
    proxy, transport = _asker_proxy(serialize=True)
    assert transport.routing.serialize is True
    assert sum(isinstance(m, host._SerializeClientRequests) for m in proxy.middleware) == 1
    proxy, transport = _asker_proxy()
    assert transport.routing.serialize is False
    assert not any(isinstance(m, host._SerializeClientRequests) for m in proxy.middleware)


# --- a failed call's upstream stderr (attach_stderr_on_error, issue #227) ------------
#
# A stdio child's traceback goes to its stderr, which by default only reaches the bridge's
# log: the caller gets a bare error. With serialize_client_requests one request holds the
# child at a time, so what it writes to stderr meanwhile is that request's, and the opt-in
# attach_stderr_on_error appends it to a failed call (tests/stderr_stdio_server_fixture.py).

_STDERR_FIXTURE = str(Path(__file__).with_name("stderr_stdio_server_fixture.py"))


def _stderr_proxy(serialize: bool = True, attach: bool = True, **extra):
    spec = {"command": sys.executable, "args": [_STDERR_FIXTURE], "name": "stderr", **extra}
    if serialize:
        spec["serialize_client_requests"] = True
    if attach:
        spec["attach_stderr_on_error"] = True
    transport = host._build_transport(spec)
    with patch.object(host, "_build_transport", return_value=transport):
        return host.build_proxy(spec), transport


def _texts(result) -> list[str]:
    return [block.text for block in result.content]


def _stderr_of(result) -> list[str]:
    """The lines of the appended stderr block ([] when there is none)."""
    blocks = [t for t in _texts(result) if t.startswith(host.STDERR_MARKER)]
    assert len(blocks) <= 1
    return blocks[0].splitlines()[1:] if blocks else []


@pytest.mark.asyncio
async def test_failed_call_carries_its_upstream_stderr(capsys):
    """Opt-in: an ``isError`` result gains one block, under the marker, with what the child
    wrote to stderr during the call; the line still reaches the bridge's own stderr (the
    server's log) as before."""
    proxy, transport = _stderr_proxy()
    try:
        async with Client(proxy, mode="legacy") as client:
            result = await client.call_tool_mcp("fail", {"line": "Traceback: kaboom at line 7"})
    finally:
        await transport.disconnect()
    assert result.is_error
    assert _texts(result)[0] == "boom"
    assert _stderr_of(result) == ["Traceback: kaboom at line 7"]
    assert "Traceback: kaboom at line 7" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_stderr_is_not_attached_when_the_flag_is_off():
    proxy, transport = _stderr_proxy(attach=False)
    assert transport.routing.stderr is None
    try:
        async with Client(proxy, mode="legacy") as client:
            result = await client.call_tool_mcp("fail", {"line": "Traceback: kaboom"})
    finally:
        await transport.disconnect()
    assert result.is_error and _texts(result) == ["boom"]


def test_stderr_is_not_teed_without_serialization():
    """Unattributable without serialization, so the child's stderr isn't even teed."""
    proxy, transport = _stderr_proxy(serialize=False)
    assert transport.routing.stderr is None and transport.log_file is None


@pytest.mark.asyncio
async def test_successful_call_carries_no_stderr():
    proxy, transport = _stderr_proxy()
    try:
        async with Client(proxy, mode="legacy") as client:
            result = await client.call_tool_mcp("ok", {"line": "just chatting on stderr"})
    finally:
        await transport.disconnect()
    assert not result.is_error and _texts(result) == ["fine"]


@pytest.mark.asyncio
async def test_failed_call_with_a_silent_stderr_is_unchanged():
    proxy, transport = _stderr_proxy()
    try:
        async with Client(proxy, mode="legacy") as client:
            result = await client.call_tool_mcp("fail", {})
    finally:
        await transport.disconnect()
    assert result.is_error and _texts(result) == ["boom"]


@pytest.mark.asyncio
async def test_raised_tool_error_becomes_an_error_result_with_stderr():
    """A JSON-RPC error from the child (raised as a ToolError in the proxy) reads like an
    ``isError`` result: FastMCP's message first, then the stderr block."""
    proxy, transport = _stderr_proxy()
    try:
        async with Client(proxy, mode="legacy") as client:
            result = await client.call_tool_mcp("rpc_error", {"line": "ValueError: no such row"})
    finally:
        await transport.disconnect()
    assert result.is_error
    assert "exploded" in _texts(result)[0]
    assert _stderr_of(result) == ["ValueError: no such row"]


@pytest.mark.asyncio
async def test_queued_call_never_carries_the_previous_calls_stderr():
    """Two callers on one child: each failure carries its own stderr only — the second,
    queued behind the first, never sees the first's lines (nor the reverse)."""
    proxy, transport = _stderr_proxy()
    try:
        async with (
            Client(proxy, mode="legacy") as alice,
            Client(proxy, mode="legacy") as bob,
        ):
            await alice.call_tool_mcp("ok", {})  # connect the child first
            first = asyncio.create_task(
                alice.call_tool_mcp("fail", {"line": "alice's traceback", "delay": 0.4})
            )
            await asyncio.sleep(0.1)
            second = await bob.call_tool_mcp("fail", {"line": "bob's traceback"})
            first = await first
    finally:
        await transport.disconnect()
    assert _stderr_of(first) == ["alice's traceback"]
    assert _stderr_of(second) == ["bob's traceback"]


@pytest.mark.asyncio
async def test_attached_stderr_is_scrubbed():
    proxy, transport = _stderr_proxy()
    secret = "sk-live-0123456789abcdef"
    try:
        async with Client(proxy, mode="legacy") as client:
            result = await client.call_tool_mcp(
                "fail", {"line": f"request failed: Authorization: Bearer {secret}"}
            )
    finally:
        await transport.disconnect()
    (line,) = _stderr_of(result)
    assert secret not in line and "<redacted>" in line


@pytest.mark.asyncio
async def test_attached_stderr_hides_the_servers_secret_env_values():
    """A child can echo a bare secret value that debug.scrub doesn't recognize; the
    server's sealed env values (``secret_env_keys``) are hidden before attaching."""
    secret = "sk-live-0123456789abcdef"
    proxy, transport = _stderr_proxy(
        env={"API_KEY": secret, "REGION": "eu-west-1"}, secret_env_keys=["API_KEY"]
    )
    try:
        async with Client(proxy, mode="legacy") as client:
            result = await client.call_tool_mcp(
                "fail", {"line": f"upstream rejected credential {secret} in eu-west-1"}
            )
    finally:
        await transport.disconnect()
    (line,) = _stderr_of(result)
    assert secret not in line
    assert line == "upstream rejected credential <hidden> in eu-west-1"


def test_secret_values_include_short_ones():
    """The attached block goes to callers: a sealed value is hidden however short."""
    spec = {
        "env": {"PIN": "42", "EMPTY": "", "K": "longer-value"},
        "secret_env_keys": ["PIN", "EMPTY", "K"],
    }
    assert host._secret_values(spec) == ["longer-value", "42"]


def test_bridge_payload_names_secret_env_keys_only_with_attach():
    from dataclasses import replace

    from app.bridge.spec import bridge_payload
    from app.runners.base import ProcessSpec

    spec = ProcessSpec(command="x", env={"K": "v"}, secret_env_keys=["K"])
    assert "secret_env_keys" not in bridge_payload(spec, "n", mcp_http=True, rest_openapi=False)
    spec = replace(spec, serialize_client_requests=True, attach_stderr_on_error=True)
    payload = bridge_payload(spec, "n", mcp_http=True, rest_openapi=False)
    assert payload["secret_env_keys"] == ["K"]


@pytest.mark.asyncio
async def test_modern_caller_failure_carries_its_upstream_stderr():
    """A 2026-07-28 caller's tools/call runs as a turn; its window is the turn's."""
    proxy, transport = _stderr_proxy()
    try:
        async with Client(proxy) as client:
            assert client.protocol_version in host.MODERN_PROTOCOL_VERSIONS
            result = await client.call_tool_mcp("fail", {"line": "modern traceback"})
            routing = transport.routing
            assert not routing.lock.locked() and routing.turn is None
    finally:
        await transport.disconnect()
    assert result.is_error and _stderr_of(result) == ["modern traceback"]


@pytest.mark.asyncio
async def test_rest_surface_failure_carries_upstream_stderr():
    """REST resolves through the same proxy, so its ``is_error`` envelope gets it too."""
    proxy, transport = _stderr_proxy()
    try:
        routes = host.build_rest_routes(proxy, {"name": "stderr"})
        call = next(r for r in routes if r.path == "/rest/{tool}")
        request = MagicMock()
        request.path_params = {"tool": "fail"}
        request.body = AsyncMock(return_value=b'{"line": "rest traceback"}')
        with anyio.fail_after(10):
            envelope = json.loads((await call.endpoint(request)).body)
    finally:
        await transport.disconnect()
    assert envelope["is_error"] is True
    texts = [block["text"] for block in envelope["content"]]
    assert texts == ["boom", f"{host.STDERR_MARKER}\nrest traceback"]


def test_stderr_block_keeps_the_last_lines_within_the_cap():
    lines = [f"line {i}" for i in range(100)]
    block = host._stderr_block(lines).text.splitlines()
    assert block[0] == host.STDERR_MARKER
    assert block[1:] == [f"line {i}" for i in range(80, 100)]  # the last 20
    big = host._stderr_block(["x" * 1500, "y" * 1500]).text
    assert len(big.encode()) <= len(host.STDERR_MARKER) + 1 + host._STDERR_ATTACH_BYTES
    assert big.splitlines()[1:] == ["y" * 1500]  # the older line doesn't fit
    huge = host._stderr_block(["z" * 10_000]).text.splitlines()[1]
    assert huge.startswith("…") and len(huge.encode()) <= host._STDERR_ATTACH_BYTES


def test_stderr_tee_hides_a_secret_before_the_line_cap():
    """The tee caps a line at _STDERR_LINE_MAX; a secret straddling that cap must be
    hidden whole first, never left as a visible prefix — at a newline-terminated line's
    cap, and at a newline-less flood's cut, across chunk boundaries too."""
    secret = "S" * 32 + "0123456789abcdef0123456789abcdef"  # 64 chars
    cap = host._STDERR_LINE_MAX

    tee = host._StderrTee()
    tee.secrets = [secret]
    tee._file(("x" * (cap - 16) + secret + "\n").encode())
    (line,) = tee.window(0, tee._read)
    assert line == "x" * (cap - 16) + "<hidden>"

    flood = host._StderrTee()
    flood.secrets = [secret]
    data = ("y" * (cap - 10) + secret + "y" * 50).encode()
    for at in range(0, len(data), 1000):  # arrives in pieces, no newline at all
        flood._file(data[at : at + 1000])
    lines = flood.window(0, flood._read)
    assert all(secret[:8] not in text for text in lines), lines
    assert any("<hidden>" in text for text in lines)
    tee.writer.close()
    flood.writer.close()


def test_stderr_tee_hides_a_secret_longer_than_the_line_cap():
    """A secret longer than _STDERR_LINE_MAX (a PEM key, say) arriving across chunks is
    held whole until it can be hidden, never filed in pieces; and a line still waiting
    for the rest of a secret shows no prefix of it."""
    secret = "K" + "".join(chr(ord("a") + i % 26) for i in range(5993))  # 5,994 chars
    tee = host._StderrTee()
    tee.secrets = [secret]
    data = (secret + "\n").encode()
    tee._file(data[:5000])
    assert all(secret[:16] not in text for text in tee.window(0, tee._read))
    tee._file(data[5000:])
    lines = tee.window(0, tee._read)
    assert lines == ["<hidden>"], [line[:40] for line in lines]

    pending = host._StderrTee()
    pending.secrets = ["sk-live-0123456789abcdef"]
    pending._file(b"auth failed with sk-live-0123")  # the rest never came
    assert pending.window(0, pending._read) == ["auth failed with <hidden>"]
    tee.writer.close()
    pending.writer.close()


def test_stderr_tee_hides_a_secret_split_inside_a_multibyte_character():
    """A ring edge that splits a multibyte character inside a secret must not turn its
    bytes into replacement characters the partial match no longer recognizes: the
    matching is on raw bytes, before decoding."""
    secret = "密碼-super-secret-0123456789"
    ring = host._StderrTee()
    ring.secrets = [secret]
    data = secret.encode() + b"\n" + b" " * host._STDERR_RING_BYTES
    ring._file(data[: host._STDERR_RING_BYTES + 1])  # overflow by one: drops the 1st byte
    assert ring._base == 1
    lines = ring.window(0, ring._read)
    assert lines == ["<hidden>"], lines
    ring.writer.close()


def test_stderr_tee_hides_a_multiline_secret():
    """A secret spanning lines (a PEM key) is hidden over the raw stream before it is split
    into lines, so neither of its lines reaches the block."""
    secret = "-----BEGIN KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END KEY-----"
    tee = host._StderrTee()
    tee.secrets = [secret]
    tee._file(f"loading key\n{secret}\nfailed\n".encode())
    assert tee.window(0, tee._read) == ["loading key", "<hidden>", "failed"]
    tee.writer.close()


def test_stderr_tee_hides_a_secret_cut_by_the_window_or_the_ring():
    """A secret crossing a window edge is found by looking past it, and one whose head the
    ring already dropped has its visible tail hidden: no part of it is shown."""
    secret = "sk-live-0123456789abcdef"
    tee = host._StderrTee()
    tee.secrets = [secret]
    tee._file(f"before {secret} after\n".encode())
    mid = len("before sk-live-0123")
    assert tee.window(mid, tee._read) == ["<hidden> after"]
    assert tee.window(0, mid) == ["before <hidden>"]

    ring = host._StderrTee()
    ring.secrets = [secret]
    # 15 bytes overflow the ring: "yyyyy" and the secret's first 10 characters drop out.
    ring._file(b"yyyyy" + secret.encode() + b" tail\n" + b"x" * (host._STDERR_RING_BYTES - 20))
    assert ring._base == 15
    assert ring.window(0, ring._read)[0] == "<hidden> tail"
    tee.writer.close()
    ring.writer.close()


@pytest.mark.asyncio
async def test_stderr_tee_windows_lines_by_stream_position(capsys):
    """A window is a range of stream positions: a line written before the window opened
    stays out of it even when the pump files it later, a newline-less tail counts, and
    every byte still reaches the bridge's stderr."""
    tee = host._StderrTee()
    tee.writer.write("before\n")
    tee.writer.flush()
    start = tee.mark()  # "before" still sits unread in the pipe
    tee.start()
    tee.writer.write("during one\n\nduring two\npartial")
    tee.writer.flush()
    end = await tee.settled_mark()
    assert tee.window(start, end) == ["during one", "during two", "partial"]
    assert tee.window(0, start) == ["before"]
    assert "before\nduring one\n\nduring two\npartial" in capsys.readouterr().err


# --- tool aliases: extra names that call a tool without being listed ----------


@pytest.mark.asyncio
async def test_alias_calls_its_tool_without_being_listed():
    """An alias answers calls for its tool, so a client holding an old name keeps
    working, while tools/list shows the tool once, under its real name."""
    proxy = _proxy_with(tool_overrides={"add": {"aliases": ["plus", "sum_two"]}})
    async with Client(proxy) as client:
        assert {t.name for t in await client.list_tools()} == {"add", "secret", "echo"}
        assert (await client.call_tool("plus", {"a": 2, "b": 3})).data == 5
        assert (await client.call_tool("sum_two", {"a": 1, "b": 1})).data == 2
        assert (await client.call_tool("add", {"a": 1, "b": 2})).data == 3


@pytest.mark.asyncio
async def test_alias_keeps_a_renamed_tools_old_name_working():
    """Renaming retires the upstream name; aliasing it back keeps callers on the old
    name working while the tool is listed under the new one."""
    proxy = _proxy_with(tool_overrides={"add": {"name": "sum_numbers", "aliases": ["add"]}})
    async with Client(proxy) as client:
        assert {t.name for t in await client.list_tools()} == {"sum_numbers", "secret", "echo"}
        assert (await client.call_tool("add", {"a": 2, "b": 3})).data == 5
        assert (await client.call_tool("sum_numbers", {"a": 2, "b": 3})).data == 5


@pytest.mark.asyncio
async def test_a_hidden_tools_aliases_are_refused():
    proxy = _proxy_with(
        disabled_tools=["secret"], tool_overrides={"secret": {"aliases": ["peek"]}}
    )
    async with Client(proxy) as client:
        with pytest.raises(ToolError, match="Unknown tool"):
            await client.call_tool("peek", {})


@pytest.mark.asyncio
async def test_a_live_tool_beats_an_alias_of_its_name():
    """An upstream that gains a tool with an alias's name wins it, as with renames: the
    alias goes inert rather than shadowing a real tool."""
    proxy = _proxy_with(tool_overrides={"add": {"aliases": ["echo"]}})
    async with Client(proxy) as client:
        assert (await client.call_tool("echo", {"s": "hi"})).data == "hi"


@pytest.mark.asyncio
async def test_an_alias_never_reaches_a_tool_renamed_onto_its_sources_name():
    """Codex on #246: with `secret` hidden and `add` renamed onto its name, the alias of
    `secret` must stay refused, not run `add`, which now answers to that name."""
    proxy = _proxy_with(
        disabled_tools=["secret"],
        tool_overrides={"add": {"name": "secret"}, "secret": {"aliases": ["peek"]}},
    )
    async with Client(proxy) as client:
        with pytest.raises(ToolError, match="Unknown tool"):
            await client.call_tool("peek", {})
        assert (await client.call_tool("secret", {"a": 1, "b": 2})).data == 3  # `add`
