"""Group registry tests — the registry, the group hub, its /g/<name> dispatcher,
startup validation, and per-group bearer scoping.

The hub is exercised fully in-memory: upstream FastMCP servers stand in for the
loopback bridges via the hub's injectable transport factory (the same seam
``test_bridge_host`` patches), and a fake supervisor supplies the running topology.
No subprocess is ever spawned. Route tests reuse the ``test_proxy`` patterns
(TestClient + stubbed supervisor/hub state).
"""

from __future__ import annotations

import asyncio
import gc
import json
from contextlib import asynccontextmanager, nullcontext
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from fastmcp import FastMCP
from fastmcp.client.transports import FastMCPTransport
from sqlmodel import Session
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from conftest import LOOPBACK

from app.db import get_engine, repo
from app.db.models import Server, Token
from app.groups import registry
from app.groups.hub import GroupHub
from app.main import app, create_app
from app.registry import service
from app.registry import settings as runtime_settings
from app.supervisor.supervisor import Supervisor
from app.util import hash_token, new_id, new_token



@pytest.fixture(autouse=True, scope="module")
def _init_db():
    """Hub tests hit the shared engine directly (no TestClient lifespan to create
    tables first)."""
    from app.db import init_db

    init_db()


@pytest.fixture
def clean_settings():
    yield
    with Session(get_engine()) as session:
        runtime_settings.write(session, {"groups": {}, "default_auth_provider": "none"})


async def _parked_reconciler(self):
    """Park the reconcile loop so a queued activation stays observable in the
    supervisor instead of being consumed by the next pass."""
    await asyncio.Event().wait()


def _write_groups(groups: dict, **changes) -> None:
    with Session(get_engine()) as session:
        runtime_settings.write(session, {"groups": groups, **changes})


def _make_upstream(name: str, tool_name: str) -> FastMCP:
    srv = FastMCP(name)

    @srv.tool(name=tool_name)
    def tool(q: str) -> str:
        return f"{name}:{q}"

    return srv


class _BrokenTransport(FastMCPTransport):
    """Fails on connect, like a bridge whose process just died."""

    def __init__(self):
        super().__init__(FastMCP("dead"))

    def connect_session(self, **kwargs):
        raise ConnectionError("connection refused (dead bridge)")


def _hub_for(upstreams: dict[str, FastMCP | FastMCPTransport]) -> GroupHub:
    """Hub whose transport factory resolves the synthetic bridge URLs to in-memory
    upstreams, keyed by host (see ``_endpoints``)."""

    def factory(url: str):
        host = url.removeprefix("http://").split(":", 1)[0]
        upstream = upstreams[host]
        return upstream if isinstance(upstream, FastMCPTransport) else FastMCPTransport(upstream)

    return GroupHub(transport_factory=factory)


def _endpoints(*servers: Server) -> SimpleNamespace:
    """Fake supervisor: every given server is 'running' on a synthetic endpoint whose
    host doubles as the transport-factory key."""
    return SimpleNamespace(
        running_endpoints=lambda: [
            (s.id, s.slug, f"up-{s.slug}", 49000 + i) for i, s in enumerate(servers)
        ],
        request_started=lambda _: None,  # a parked turn's hold (see _Supervisor)
        request_finished=lambda _: None,
    )


def _mk_server(session: Session, name: str, **kw) -> SimpleNamespace:
    """Create a (disabled) server row and capture id/slug while the session is open
    (the ORM instance detaches when the caller's session closes)."""
    srv = service.create_server(
        session, name=name, runner="npx", command="npx", args=["-y", "pkg"], **kw
    )
    return SimpleNamespace(id=srv.id, slug=srv.slug)


async def _rpc(asgi_app, method: str, params: dict | None = None, session_id: str | None = None):
    """One JSON-RPC call against a group's Streamable-HTTP app; returns
    (result-or-error dict, mcp-session-id header). Handles SSE and JSON bodies."""
    headers = {
        "content-type": "application/json",
        "accept": "application/json, text/event-stream",
    }
    if session_id:
        headers["mcp-session-id"] = session_id
    transport = httpx.ASGITransport(app=asgi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://grp") as client:
        r = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
            headers=headers,
        )
    assert r.status_code == 200, r.text
    body = r.text
    if "text/event-stream" in r.headers.get("content-type", ""):
        data_lines = [ln for ln in body.splitlines() if ln.startswith("data:")]
        payload = json.loads(data_lines[-1].removeprefix("data:").strip())
    else:
        payload = json.loads(body)
    return payload, r.headers.get("mcp-session-id")


_INIT_PARAMS = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "test", "version": "0"},
}


async def _list_tool_names(asgi_app) -> list[str]:
    _, session_id = await _rpc(asgi_app, "initialize", _INIT_PARAMS)
    payload, _ = await _rpc(asgi_app, "tools/list", session_id=session_id)
    assert "result" in payload, payload
    return sorted(t["name"] for t in payload["result"]["tools"])


# --- registry: resolution + validation ---------------------------------------- #


def test_registry_resolve_wildcard_and_explicit(clean_settings):
    with Session(get_engine()) as session:
        a = _mk_server(session, "Reg A")
        b = _mk_server(session, "Reg B")
    try:
        _write_groups({"all": "*", "pick": [a.id]})
        with Session(get_engine()) as session:
            assert set(registry.resolve(session, "all")) == {a.id, b.id}
            assert registry.resolve(session, "pick") == [a.id]
            assert registry.resolve(session, "nope") is None  # unknown group -> None
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, a.id)
            repo.delete_server(session, b.id)


def test_registry_write_rejects_unknown_member(clean_settings):
    """A group referencing a nonexistent server is rejected at write time, naming the
    offending group and server id."""
    with Session(get_engine()) as session:
        with pytest.raises(registry.UnknownMemberError) as exc:
            registry.write_group(session, "bad", ["ghost-id"])
    assert exc.value.group == "bad"
    assert exc.value.server_id == "ghost-id"
    assert "bad" in str(exc.value) and "ghost-id" in str(exc.value)


def test_registry_validate_at_startup_fails_loudly(clean_settings):
    """A registry with a dangling member id (only reachable via a hand-edited DB, since
    writes validate and deletes prune) fails the boot with an error naming both."""
    # write a clean group, then delete its member out from under it to simulate the
    # inconsistent-config state validate_at_startup guards against.
    with Session(get_engine()) as session:
        srv = _mk_server(session, "Startup Victim")
    _write_groups({"team": [srv.id]})
    with Session(get_engine()) as session:
        repo.delete_server(session, srv.id)  # repo delete does NOT prune the registry
        with pytest.raises(RuntimeError) as exc:
            registry.validate_at_startup(session)
    msg = str(exc.value)
    assert "team" in msg and srv.id in msg


def test_registry_prune_server_drops_from_explicit_lists(clean_settings):
    with Session(get_engine()) as session:
        a = _mk_server(session, "Prune A")
        b = _mk_server(session, "Prune B")
    try:
        _write_groups({"wild": "*", "pair": [a.id, b.id]})
        with Session(get_engine()) as session:
            registry.prune_server(session, a.id)
            reg = registry.read(session)
        assert reg["pair"] == [b.id]  # a dropped from the explicit list
        assert reg["wild"] == "*"  # wildcard untouched
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, a.id)
            repo.delete_server(session, b.id)


def test_registry_settings_validation(clean_settings):
    with Session(get_engine()) as session:
        with pytest.raises(ValueError):  # bad name grammar
            runtime_settings.write(session, {"groups": {"Bad Name": "*"}})
        with pytest.raises(ValueError):  # member value neither "*" nor a list
            runtime_settings.write(session, {"groups": {"g": "some"}})
        with pytest.raises(ValueError):  # non-string members
            runtime_settings.write(session, {"groups": {"g": [1, 2]}})
        with pytest.raises(ValueError):  # not a mapping
            runtime_settings.write(session, {"groups": ["a", "b"]})
        # dedupe, order kept
        runtime_settings.write(session, {"groups": {"g": ["b", "a", "b"]}})
        assert runtime_settings.groups(session) == {"g": ["b", "a"]}


# --- hub: mount semantics + membership ---------------------------------------- #


async def test_hub_mounts_group_members_with_namespaced_tools(clean_settings):
    """A group's running members' tools surface under slug namespaces, and calls route
    to the right upstream."""
    with Session(get_engine()) as session:
        a = _mk_server(session, "Alpha")
        b = _mk_server(session, "My Beta")  # hyphenated slug: my-beta
    _write_groups({"all": "*"})
    try:
        hub = _hub_for({"up-alpha": _make_upstream("alpha", "hello"),
                        "up-my-beta": _make_upstream("beta", "world")})
        await hub.sync(_endpoints(a, b))
        inner = hub.app_for("all")
        assert inner is not None
        assert await _list_tool_names(inner) == ["alpha_hello", "my-beta_world"]

        _, session_id = await _rpc(inner, "initialize", _INIT_PARAMS)
        payload, _ = await _rpc(
            inner, "tools/call",
            {"name": "my-beta_world", "arguments": {"q": "x"}},
            session_id=session_id,
        )
        assert payload["result"]["content"][0]["text"] == "beta:x"
        await hub.close()
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, a.id)
            repo.delete_server(session, b.id)


async def test_hub_explicit_membership_is_a_subset(clean_settings):
    """A group with an explicit member list bundles only those servers."""
    with Session(get_engine()) as session:
        a = _mk_server(session, "Sel A")
        b = _mk_server(session, "Sel B")
    _write_groups({"pick": [a.id]})
    try:
        hub = _hub_for({"up-sel-a": _make_upstream("a", "one"),
                        "up-sel-b": _make_upstream("b", "two")})
        await hub.sync(_endpoints(a, b))
        assert await _list_tool_names(hub.app_for("pick")) == ["sel-a_one"]
        await hub.close()
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, a.id)
            repo.delete_server(session, b.id)


async def test_hub_multiple_groups_coexist(clean_settings):
    """Two groups mount independent bundles from the same running topology."""
    with Session(get_engine()) as session:
        a = _mk_server(session, "Multi A")
        b = _mk_server(session, "Multi B")
    _write_groups({"ga": [a.id], "gb": [b.id]})
    try:
        hub = _hub_for({"up-multi-a": _make_upstream("a", "one"),
                        "up-multi-b": _make_upstream("b", "two")})
        await hub.sync(_endpoints(a, b))
        assert await _list_tool_names(hub.app_for("ga")) == ["multi-a_one"]
        assert await _list_tool_names(hub.app_for("gb")) == ["multi-b_two"]
        await hub.close()
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, a.id)
            repo.delete_server(session, b.id)


async def test_hub_empty_group_serves_empty_bundle(clean_settings):
    """A group with no running members is a valid, tool-less bundle (documented
    behavior): initialize works and tools/list is empty — not a 404 or 503."""
    _write_groups({"empty": []})
    hub = _hub_for({})
    try:
        await hub.sync(_endpoints())  # nothing running
        inner = hub.app_for("empty")
        assert inner is not None
        assert await _list_tool_names(inner) == []
        await hub.close()
    finally:
        pass


async def test_hub_removed_group_is_torn_down(clean_settings):
    with Session(get_engine()) as session:
        a = _mk_server(session, "Gone Group")
    _write_groups({"g": [a.id]})
    try:
        hub = _hub_for({"up-gone-group": _make_upstream("a", "hello")})
        await hub.sync(_endpoints(a))
        assert hub.app_for("g") is not None
        _write_groups({})  # group removed from the registry
        await hub.sync(_endpoints(a))
        assert hub.app_for("g") is None
        await hub.close()
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, a.id)


async def test_hub_excludes_members_with_incompatible_auth(clean_settings):
    """Protected members require the same provider as the group. Bearer and OAuth
    credentials are not interchangeable; open members are safe behind either."""
    with Session(get_engine()) as session:
        open_srv = _mk_server(session, "Open One")
        locked = _mk_server(session, "Locked One", auth_provider="bearer")
        oauth = _mk_server(session, "OAuth One", auth_provider="oauth")
    _write_groups({"all": "*"}, default_auth_provider="none")
    hub = _hub_for({"up-open-one": _make_upstream("o", "free"),
                    "up-locked-one": _make_upstream("l", "secret"),
                    "up-oauth-one": _make_upstream("x", "oauth")})
    try:
        await hub.sync(_endpoints(open_srv, locked, oauth))
        assert await _list_tool_names(hub.app_for("all")) == ["open-one_free"]

        # Bearer protects the open and bearer members, but cannot stand in for OAuth.
        _write_groups({"all": "*"}, default_auth_provider="bearer")
        await hub.sync(_endpoints(open_srv, locked, oauth))
        assert await _list_tool_names(hub.app_for("all")) == ["locked-one_secret", "open-one_free"]

        # OAuth protects the open and OAuth members, but cannot stand in for bearer.
        _write_groups({"all": "*"}, default_auth_provider="oauth")
        await hub.sync(_endpoints(open_srv, locked, oauth))
        assert await _list_tool_names(hub.app_for("all")) == ["oauth-one_oauth", "open-one_free"]
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, open_srv.id)
            repo.delete_server(session, locked.id)
            repo.delete_server(session, oauth.id)


async def test_hub_mounts_the_builtin_in_oauth_groups(clean_settings):
    """The built-in server resolves an OAuth group's provider token to its User (#276),
    so an OAuth group that names it mounts it like any other member."""
    with Session(get_engine()) as session:
        service.ensure_builtin(session)
        row = service.get_builtin(session)
        builtin = SimpleNamespace(id=row.id, slug=row.slug)
        open_srv = _mk_server(session, "Open One")
    hub = _hub_for({f"up-{builtin.slug}": _make_upstream("b", "whoami"),
                    "up-open-one": _make_upstream("o", "free")})
    try:
        for default in ("oauth", "none"):
            tools = [f"{builtin.slug}_whoami", "open-one_free"]
            _write_groups({"g": [builtin.id, open_srv.id]}, default_auth_provider=default)
            with Session(get_engine()) as session:
                service.update_server(session, builtin.id, {"auth_provider": "none"})
            await hub.sync(_endpoints(builtin, open_srv))
            assert await _list_tool_names(hub.app_for("g")) == tools
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, open_srv.id)
            repo.delete_server(session, builtin.id)  # an enabled row would skew later tests


async def test_hub_unchanged_topology_is_a_noop_swap(clean_settings):
    with Session(get_engine()) as session:
        a = _mk_server(session, "Stable")
    _write_groups({"g": "*"})
    try:
        hub = _hub_for({"up-stable": _make_upstream("s", "t")})
        sup = _endpoints(a)
        await hub.sync(sup)
        first = hub.app_for("g")
        await hub.sync(sup)
        assert hub.app_for("g") is first  # same instance kept — no rebuild churn
        await hub.close()
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, a.id)


async def test_hub_reswaps_when_a_replacement_reuses_slug_and_port(clean_settings):
    """A member deleted and replaced by a new server on the SAME slug and port is a
    different server, so the instance must be rebuilt.

    Ports are runtime, not identity, and the allocator hands back the lowest free
    one — so this collision is ordinary, not exotic. Keyed on (slug, host, port)
    alone the swap was skipped and the instance kept the DELETED server's id in
    `members`, attributing every later group call to a row `bump_usage` drops."""
    with Session(get_engine()) as session:
        first = _mk_server(session, "Recycled")
    second = None  # bound before the try: the finally cleans up whatever exists
    _write_groups({"g": "*"})
    hub = _hub_for({"up-recycled": _make_upstream("s", "t")})
    try:
        await hub.sync(_endpoints(first))
        assert hub.mounted_members("g") == {first.slug: first.id}

        # The replacement takes the same slug and lands on the same port.
        with Session(get_engine()) as session:
            repo.delete_server(session, first.id)
            second = _mk_server(session, "Recycled")
        assert second.slug == first.slug and second.id != first.id

        await hub.sync(_endpoints(second))
        assert hub.mounted_members("g") == {second.slug: second.id}, (
            "the instance still names the deleted server"
        )
    finally:
        # Cleanup runs even if hub.close() raises, and never masks the real failure
        # with an UnboundLocalError from a test that failed before `second` existed.
        try:
            await hub.close()
        finally:
            with Session(get_engine()) as session:
                for created in (first, second):
                    if created is not None:
                        repo.delete_server(session, created.id)


async def test_auth_transition_blocks_reconcile_and_serves_no_stale_bundle(clean_settings):
    with Session(get_engine()) as session:
        server = _mk_server(session, "Transition")
    _write_groups({"g": "*"})
    hub = _hub_for({"up-transition": _make_upstream("t", "ready")})
    supervisor = _endpoints(server)
    try:
        await hub.sync(supervisor)
        assert hub.app_for("g") is not None

        async with hub.auth_transition():
            assert hub.app_for("g") is None
            reconcile = asyncio.create_task(hub.sync(supervisor))
            await asyncio.sleep(0)
            assert not reconcile.done()  # the old auth state cannot rebuild mid-write

        assert hub.app_for("g") is None  # fail closed until the queued reconcile finishes
        await reconcile
        assert hub.app_for("g") is not None
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, server.id)


async def test_hub_dead_upstream_is_skipped_not_fatal(clean_settings):
    """A mounted-but-dead bridge (crashed between reconciles) only loses its own
    namespace — list_tools still returns the healthy members' tools."""
    with Session(get_engine()) as session:
        ok = _mk_server(session, "Healthy")
        dead = _mk_server(session, "Dead")
    _write_groups({"g": "*"})
    try:
        hub = _hub_for({"up-healthy": _make_upstream("h", "works"),
                        "up-dead": _BrokenTransport()})
        await hub.sync(_endpoints(ok, dead))
        assert await _list_tool_names(hub.app_for("g")) == ["healthy_works"]
        await hub.close()
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, ok.id)
            repo.delete_server(session, dead.id)


async def test_hub_one_groups_swap_failure_does_not_block_others(clean_settings):
    """A single group's build failure must fail closed for that group (app_for -> None,
    the dispatcher 503s it) without starving the other groups' convergence in the same
    pass."""
    with Session(get_engine()) as session:
        good = _mk_server(session, "Good Member")
        bad = _mk_server(session, "Bad Member")
    _write_groups({"g-good": [good.id], "g-bad": [bad.id]})
    try:
        def factory(url: str):
            if url.startswith("http://up-bad-member"):
                raise RuntimeError("boom building bad group's proxy")
            return FastMCPTransport(_make_upstream("g", "works"))

        hub = GroupHub(transport_factory=factory)
        await hub.sync(_endpoints(good, bad))
        # the healthy group converged; the failing one failed closed (no stale instance)
        assert hub.app_for("g-good") is not None
        assert await _list_tool_names(hub.app_for("g-good")) == ["good-member_works"]
        assert hub.app_for("g-bad") is None
        await hub.close()
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, good.id)
            repo.delete_server(session, bad.id)


async def test_resync_failure_invalidates_every_group_before_teardown(clean_settings):
    """A broad hub failure must make every mounted group unreachable before any
    runner teardown can block or fail."""
    from app.api.util import resync_groups

    _write_groups({"first": [], "second": []})
    hub = _hub_for({})
    await hub.sync(_endpoints())
    assert hub.app_for("first") is not None
    assert hub.app_for("second") is not None

    teardown_started = asyncio.Event()
    allow_teardown = asyncio.Event()
    first_runner = hub._instances["first"].runner
    original_close = first_runner.close

    async def blocking_close():
        teardown_started.set()
        await allow_teardown.wait()
        await original_close()

    async def broken_sync(_supervisor):
        raise RuntimeError("broad sync failure")

    first_runner.close = blocking_close
    hub.sync = broken_sync
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(groups=hub, supervisor=object()))
    )

    task = asyncio.create_task(resync_groups(request))
    try:
        await asyncio.sleep(0)
        assert teardown_started.is_set()
        assert hub.app_for("first") is None
        assert hub.app_for("second") is None
    finally:
        allow_teardown.set()
        await task
        await hub.close()


async def test_hub_close_attempts_every_runner_after_one_fails(caplog):
    closed = []

    class Runner:
        def __init__(self, name: str, fail: bool = False):
            self.name = name
            self.fail = fail

        async def close(self):
            closed.append(self.name)
            if self.fail:
                raise RuntimeError(f"{self.name} failed")

    hub = _hub_for({})
    hub._instances = {
        "bad": SimpleNamespace(runner=Runner("bad", fail=True)),
        "good": SimpleNamespace(runner=Runner("good")),
    }
    caplog.set_level("ERROR", logger="app.groups.hub")

    await hub.close()

    assert closed == ["bad", "good"]
    assert hub._instances == {}
    assert "group runner close failed" in caplog.text


def test_internal_hop_never_forwards_authorization():
    """A group's bearer token authorizes the whole bundle; the hub's internal hop to
    the loopback bridges must not propagate it (a remote-runner bridge would forward it
    once more, leaking it to arbitrary upstreams)."""
    from fastmcp.server.providers.proxy import ProxyClient

    from app.groups.hub import _default_transport

    # premise: fastmcp's ProxyClient turns caller-credential forwarding ON by default —
    # if this ever changes, the override in _make_proxy is dead code to revisit
    plain = ProxyClient(_default_transport("http://127.0.0.1:1/mcp"))
    assert plain._transport_options.forward_incoming_headers is True

    proxy = GroupHub()._make_proxy("s", "http://127.0.0.1:1/mcp")
    # The per-request client the proxy actually connects with.
    assert proxy.client_factory()._transport_options.forward_incoming_headers is False


# --- /g/<name> route ----------------------------------------------------------- #


async def _fake_inner(scope, receive, send):
    await JSONResponse(
        {"path": scope["path"], "root_path": scope.get("root_path", "")}
    )(scope, receive, send)


async def _fake_inner_endpoint(request):
    return JSONResponse(
        {
            "path": request.scope["path"],
            "root_path": request.scope.get("root_path", ""),
            "app_root_path": request.scope.get("app_root_path", ""),
        }
    )


_routed_fake_inner = Starlette(
    routes=[Route("/mcp", _fake_inner_endpoint, methods=["POST"])]
)


def _stub_group(client: TestClient, name: str, inner=_fake_inner) -> None:
    """Route the dispatcher to a fake inner app for ``name`` by overriding the hub's
    ``app_for`` (not by poking ``_instances``): the background reconciler rebuilds an
    instance for every declared group — including an empty one — so a raw ``_instances``
    entry would race that rebuild. Overriding ``app_for`` wins deterministically. Also
    stops the reconciler's sync hook, the way test_proxy stubs supervisor.endpoint."""
    client.app.state.supervisor.on_converged = None
    hub = client.app.state.groups
    prev = hub.app_for
    hub.app_for = lambda n, _prev=prev: inner if n == name else _prev(n)


def _mint_token(scope: str = "all") -> str:
    raw = new_token()
    with Session(get_engine()) as session:
        repo.create_token(
            session,
            Token(id=new_id(), name="t", token_hash=hash_token(raw), prefix=raw[:12], scope=scope),
        )
    return raw


def test_route_404_for_unknown_group(clean_settings):
    """An unknown group name is a clean 404 (never a 500), same body shape as an
    unknown /s slug."""
    with TestClient(app) as client:
        r = client.post("/g/nope/mcp", headers=LOOPBACK)
        assert r.status_code == 404
        assert "unknown group" in r.text


def test_route_rejects_off_allowlist_host(clean_settings):
    _write_groups({"g": "*"})
    with TestClient(app) as client:
        r = client.post("/g/g/mcp", headers={"host": "evil.example"})
        assert r.status_code == 403


def test_route_503_when_group_not_built(clean_settings):
    """The group exists in the registry but the hub hasn't built it yet (transient).
    Force that state by overriding app_for -> None (poking _instances would race the
    reconciler, which rebuilds an instance for every declared group)."""
    _write_groups({"g": "*"})
    with TestClient(create_app()) as client:
        client.app.state.supervisor.on_converged = None
        client.app.state.groups.app_for = lambda name: None
        r = client.post("/g/g/mcp", headers=LOOPBACK)
        assert r.status_code == 503
        assert "not ready" in r.text


def test_route_delegates_with_mount_scope(clean_settings):
    """The dispatcher delegates to the group's app with Mount's scope shape: full path,
    root_path extended by /g/<name> — so the inner app's routing resolves /mcp."""
    _write_groups({"team": "*"})
    with TestClient(create_app()) as client:
        _stub_group(client, "team")
        r = client.post("/g/team/mcp", headers=LOOPBACK)
        assert r.status_code == 200
        body = r.json()
        assert body["root_path"].endswith("/g/team")
        # what Starlette routing matches against (get_route_path) is the remainder
        assert body["path"].removeprefix(body["root_path"]) == "/mcp"


def test_route_delegates_when_proxy_strips_app_root_path(clean_settings):
    """Parse the group relative to /g when an upstream proxy strips app_root_path."""
    _write_groups({"team": "*"})
    with TestClient(create_app(), root_path="/mcpelevator") as client:
        _stub_group(client, "team", _routed_fake_inner)
        r = client.post("/g/team/mcp", headers=LOOPBACK)
        assert r.status_code == 200
        assert r.json() == {
            "path": "/g/team/mcp",
            "root_path": "/g/team",
            "app_root_path": "/mcpelevator",
        }


def test_route_bearer_matrix(clean_settings):
    """Default 'bearer': no token 401; a per-server token 403 (can't authorize the
    bundle); a group-scoped token passes for its own group and reaches the hub."""
    _write_groups({"team": "*"}, default_auth_provider="bearer")
    with TestClient(create_app()) as client:
        _stub_group(client, "team")
        server_scoped = _mint_token(scope=new_id())  # some server's token
        group_scoped = _mint_token(scope="group:team")
        all_scoped = _mint_token(scope="all")

        r = client.post("/g/team/mcp", headers=LOOPBACK)
        assert r.status_code == 401

        r = client.post("/g/team/mcp", headers={**LOOPBACK, "authorization": f"Bearer {server_scoped}"})
        assert r.status_code == 403

        r = client.post("/g/team/mcp", headers={**LOOPBACK, "authorization": f"Bearer {group_scoped}"})
        assert r.status_code == 200

        r = client.post("/g/team/mcp", headers={**LOOPBACK, "authorization": f"Bearer {all_scoped}"})
        assert r.status_code == 200


def test_route_group_token_rejected_on_other_group(clean_settings):
    """A token scoped to group A hitting group B is rejected exactly like a
    wrong-server token (403), never accepted."""
    _write_groups({"a": "*", "b": "*"}, default_auth_provider="bearer")
    with TestClient(create_app()) as client:
        _stub_group(client, "a")
        _stub_group(client, "b")
        a_token = _mint_token(scope="group:a")

        r = client.post("/g/a/mcp", headers={**LOOPBACK, "authorization": f"Bearer {a_token}"})
        assert r.status_code == 200  # its own group
        r = client.post("/g/b/mcp", headers={**LOOPBACK, "authorization": f"Bearer {a_token}"})
        assert r.status_code == 403  # a different group — rejected


def test_patch_default_auth_downgrade_resyncs_group_before_returning(clean_settings):
    """PATCHing default_auth_provider bearer->none must not leave a window where a
    group's OLD mounted set (which may include bearer-only members) is served under the
    NEW unauthenticated default — the handler resyncs the hub before returning."""
    with Session(get_engine()) as session:
        locked = _mk_server(session, "Locked Down", auth_provider="bearer")
    _write_groups({"all": "*"}, default_auth_provider="bearer")
    admin = _mint_token(scope="all")
    auth = {**LOOPBACK, "authorization": f"Bearer {admin}"}
    try:
        with TestClient(app) as client:
            client.app.state.supervisor.on_converged = None  # only PATCH-time syncs
            client.app.state.supervisor.running_endpoints = lambda: [
                (locked.id, locked.slug, "127.0.0.1", 49999)
            ]
            # prime under bearer: the locked member is mounted (mounting is lazy — no
            # connection is made, so the dead port is irrelevant)
            client.app.state.groups._instances.pop("all", None)
            r = client.patch(
                "/api/settings", json={"default_auth_provider": "bearer"}, headers=auth
            )
            assert r.status_code == 200
            hub = client.app.state.groups
            assert hub._instances["all"].key == frozenset(
                {(locked.id, locked.slug, "127.0.0.1", 49999)}
            )

            # downgrade: by the time the PATCH returns, the bearer-only member is out
            r = client.patch(
                "/api/settings", json={"default_auth_provider": "none"}, headers=auth
            )
            assert r.status_code == 200
            assert hub._instances["all"].key == frozenset()  # excluded, no async gap
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, locked.id)


def test_patch_server_auth_tightening_resyncs_group_before_returning(clean_settings):
    """PATCHing a mounted member from none/inherit to explicit bearer (under default
    'none') must drop it from its groups before the response returns — not on the next
    reconcile — or its tools stay reachable unauthenticated in the gap."""
    with Session(get_engine()) as session:
        srv = _mk_server(session, "Tightened")
    _write_groups({"all": "*"}, default_auth_provider="none")
    try:
        with TestClient(app) as client:
            client.app.state.supervisor.on_converged = None  # only handler-time syncs
            client.app.state.supervisor.running_endpoints = lambda: [
                (srv.id, srv.slug, "127.0.0.1", 49998)
            ]
            client.app.state.groups._instances.pop("all", None)
            # a server PATCH touching a resync field (mcp_http) builds the initial mounted
            # set through the same _resync_groups path the tightening below exercises
            r = client.patch(
                f"/api/servers/{srv.id}", json={"mcp_http": True}, headers=LOOPBACK
            )
            assert r.status_code == 200
            hub = client.app.state.groups
            assert hub._instances["all"].key == frozenset(
                {(srv.id, srv.slug, "127.0.0.1", 49998)}
            )

            r = client.patch(
                f"/api/servers/{srv.id}", json={"auth_provider": "bearer"}, headers=LOOPBACK
            )
            assert r.status_code == 200
            assert hub._instances["all"].key == frozenset()  # dropped, no async gap
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, srv.id)


# --- API surface + no /s/all survives ------------------------------------------ #


def test_groups_api_crud_round_trip(clean_settings):
    with Session(get_engine()) as session:
        a = _mk_server(session, "Api A")
    try:
        with TestClient(app) as client:
            client.app.state.supervisor.on_converged = None
            # create
            r = client.put("/api/groups/team", json={"members": [a.id]}, headers=LOOPBACK)
            assert r.status_code == 200
            body = r.json()
            assert body["name"] == "team" and body["members"] == [a.id]
            assert body["url"].endswith("/g/team/mcp")
            # list
            r = client.get("/api/groups", headers=LOOPBACK)
            assert [g["name"] for g in r.json()] == ["team"]
            # unknown member -> 400
            r = client.put("/api/groups/bad", json={"members": ["ghost"]}, headers=LOOPBACK)
            assert r.status_code == 400
            # bad name grammar -> 400
            r = client.put("/api/groups/Bad Name", json={"members": "*"}, headers=LOOPBACK)
            assert r.status_code == 400
            # delete
            r = client.delete("/api/groups/team", headers=LOOPBACK)
            assert r.status_code == 204
            r = client.delete("/api/groups/team", headers=LOOPBACK)
            assert r.status_code == 404
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, a.id)


def test_token_scope_accepts_group_and_rejects_unknown(clean_settings):
    _write_groups({"team": "*"})
    with TestClient(app) as client:
        r = client.post("/api/tokens", json={"name": "t", "scope": "group:team"}, headers=LOOPBACK)
        assert r.status_code == 201
        assert r.json()["scope"] == "group:team"
        r = client.post("/api/tokens", json={"name": "t", "scope": "group:ghost"}, headers=LOOPBACK)
        assert r.status_code == 400


def test_deleting_a_group_revokes_its_tokens(clean_settings):
    """A group's scope string (group:<name>) is deterministic, so deleting the group
    must revoke its tokens — otherwise a same-named group recreated later would be
    silently re-authorized by the old token."""
    _write_groups({"team": "*", "other": "*"})
    with TestClient(app) as client:
        client.app.state.supervisor.on_converged = None
        team_tok = client.post(
            "/api/tokens", json={"name": "t", "scope": "group:team"}, headers=LOOPBACK
        ).json()["id"]
        other_tok = client.post(
            "/api/tokens", json={"name": "o", "scope": "group:other"}, headers=LOOPBACK
        ).json()["id"]

        r = client.delete("/api/groups/team", headers=LOOPBACK)
        assert r.status_code == 204

        ids = {t["id"] for t in client.get("/api/tokens", headers=LOOPBACK).json()}
        assert team_tok not in ids  # revoked with the group
        assert other_tok in ids  # a different group's token is untouched


def test_group_writes_take_the_config_write_lock(clean_settings):
    """The group registry serializes its validate-then-write against server writes
    (config_write_lock) so a concurrent delete can't strand a dangling member."""
    from unittest.mock import patch

    from app.registry import service as svc

    with Session(get_engine()) as session:
        a = _mk_server(session, "Lock A")
    try:
        with patch.object(svc, "config_write_lock", wraps=svc.config_write_lock) as spy:
            with Session(get_engine()) as session:
                registry.write_group(session, "g", [a.id])
                registry.delete_group(session, "g")
                registry.prune_server(session, a.id)
        assert spy.call_count == 3  # every registry write path acquired the lock
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, a.id)


def test_no_s_all_route_survives():
    """Clean break: nothing serves /s/all any more. With no server slugged "all", the
    proxy returns its generic unknown-server 404 (not a reserved aggregate mount)."""
    import app.main as main_module

    # no aggregate module remains
    with pytest.raises(ModuleNotFoundError):
        __import__("app.aggregate")
    # and no route path mentions /s/all
    for route in main_module.app.routes:
        assert getattr(route, "path", "") != "/s/all"
        assert "/s/all" not in getattr(route, "path", "")


def test_s_all_is_just_an_ordinary_server(clean_settings):
    """"all" is a normal slug now: a server slugged "all" serves at /s/all with the
    generic proxy semantics (503 when not running), proving no special mount shadows it."""
    with Session(get_engine()) as session:
        srv = service.create_server(session, name="all", runner="npx", command="npx")
        assert srv.slug == "all"
        sid = srv.id
    try:
        with TestClient(app) as client:
            r = client.post("/s/all/mcp", headers=LOOPBACK)
            # a real (but not-running) server: 503, NOT the old aggregate's behavior
            assert r.status_code == 503
            assert "not running" in r.text
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, sid)


def test_group_restart_bounces_enabled_members_only(clean_settings, monkeypatch):
    """A group owns no process — restarting it restarts each ENABLED member through the
    same per-server primitive. A disabled member has no bridge to bounce, so it comes
    back as skipped rather than failing the call."""
    monkeypatch.setattr(Supervisor, "run_forever", _parked_reconciler)
    with Session(get_engine()) as session:
        on = _mk_server(session, "Bounce On")
        off = _mk_server(session, "Bounce Off")
        service.set_enabled(session, on.id, True)
    try:
        _write_groups({"team": [on.id, off.id]})
        with TestClient(app) as client:
            client.app.state.supervisor.on_converged = None
            sup = client.app.state.supervisor
            sup.cancel_activation_request(on.id)
            sup.cancel_activation_request(off.id)

            r = client.post("/api/groups/team/restart", headers=LOOPBACK)
            assert r.status_code == 200, r.text
            body = r.json()
            assert body == {
                "name": "team",
                "restarted": [on.id],
                "skipped": [off.id],
                "failed": [],
            }
            assert sup.activation_requested_at(on.id) is not None
            assert sup.activation_requested_at(off.id) is None

            assert client.post("/api/groups/ghost/restart", headers=LOOPBACK).status_code == 404
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, on.id)
            repo.delete_server(session, off.id)


def test_group_restart_resolves_the_wildcard(clean_settings, monkeypatch):
    """A wildcard group restarts every registered (enabled) server — membership comes
    from the registry's own resolution, not a second copy of the rule."""
    monkeypatch.setattr(Supervisor, "run_forever", _parked_reconciler)
    with Session(get_engine()) as session:
        a = _mk_server(session, "Wild A")
        b = _mk_server(session, "Wild B")
        service.set_enabled(session, a.id, True)
        service.set_enabled(session, b.id, True)
    try:
        _write_groups({"everything": "*"})
        with TestClient(app) as client:
            client.app.state.supervisor.on_converged = None
            r = client.post("/api/groups/everything/restart", headers=LOOPBACK)
            assert r.status_code == 200, r.text
            assert set(r.json()["restarted"]) >= {a.id, b.id}
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, a.id)
            repo.delete_server(session, b.id)


def test_group_restart_stops_when_the_caller_stops_being_an_admin(clean_settings, monkeypatch):
    """`require_admin` is an ENTRY-time fact, and a group restart holds the request open
    across one process teardown per member. A demotion (or a revoked control token)
    committing mid-loop must stop the remaining members, not ride the entry check."""
    monkeypatch.setattr(Supervisor, "run_forever", _parked_reconciler)
    with Session(get_engine()) as session:
        a = _mk_server(session, "Demote A")
        b = _mk_server(session, "Demote B")
        service.set_enabled(session, a.id, True)
        service.set_enabled(session, b.id, True)
    try:
        _write_groups({"team": [a.id, b.id]})
        with TestClient(app) as client:
            client.app.state.supervisor.on_converged = None
            sup = client.app.state.supervisor
            sup.cancel_activation_request(a.id)
            sup.cancel_activation_request(b.id)

            import app.api.groups as groups_api

            monkeypatch.setattr(groups_api.principal_mod, "admin_now", lambda *_: False)
            r = client.post("/api/groups/team/restart", headers=LOOPBACK)
            assert r.status_code == 403, r.text
            # Denied at the FIRST member's first decision point: nothing was queued.
            assert sup.activation_requested_at(a.id) is None
            assert sup.activation_requested_at(b.id) is None
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, a.id)
            repo.delete_server(session, b.id)


def test_group_restart_reports_a_member_whose_teardown_fails(clean_settings, monkeypatch):
    """One member's teardown blowing up must not abandon the rest of the batch, nor lose
    the report: the members already bounced are stopped and queued, and the caller needs
    to know which. The failure is its own result field — not `skipped`, which means a
    member that had nothing to bounce."""
    monkeypatch.setattr(Supervisor, "run_forever", _parked_reconciler)
    with Session(get_engine()) as session:
        bad = _mk_server(session, "Teardown Bad")
        good = _mk_server(session, "Teardown Good")
        service.set_enabled(session, bad.id, True)
        service.set_enabled(session, good.id, True)
    try:
        _write_groups({"team": [bad.id, good.id]})
        with TestClient(app) as client:
            client.app.state.supervisor.on_converged = None
            sup = client.app.state.supervisor
            real_restart = Supervisor.restart

            async def flaky_restart(self, server_id, authorized=None):
                if server_id == bad.id:
                    raise RuntimeError("docker daemon is wedged")
                return await real_restart(self, server_id, authorized=authorized)

            monkeypatch.setattr(Supervisor, "restart", flaky_restart)
            sup.cancel_activation_request(good.id)

            r = client.post("/api/groups/team/restart", headers=LOOPBACK)
            assert r.status_code == 200, r.text
            assert r.json() == {
                "name": "team",
                "restarted": [good.id],
                "skipped": [],
                "failed": [bad.id],
            }
            # The member after the failure was still bounced.
            assert sup.activation_requested_at(good.id) is not None
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, bad.id)
            repo.delete_server(session, good.id)


def test_group_restart_skips_a_member_disabled_while_the_batch_runs(clean_settings, monkeypatch):
    """Same race the per-server route guards: a disable can commit while a member's stop
    awaits teardown. The per-member hook re-reads committed state, so that member ends up
    stopped (its new desired state) and reported as skipped, not restarted."""
    monkeypatch.setattr(Supervisor, "run_forever", _parked_reconciler)
    with Session(get_engine()) as session:
        a = _mk_server(session, "Race A")
        b = _mk_server(session, "Race B")
        service.set_enabled(session, a.id, True)
        service.set_enabled(session, b.id, True)
    try:
        _write_groups({"team": [a.id, b.id]})
        with TestClient(app) as client:
            client.app.state.supervisor.on_converged = None
            sup = client.app.state.supervisor
            real_stop = Supervisor._stop

            async def disabling_stop(self, server_id):
                if server_id == a.id:
                    with Session(get_engine()) as session:
                        service.set_enabled(session, a.id, False)
                return await real_stop(self, server_id)

            monkeypatch.setattr(Supervisor, "_stop", disabling_stop)
            sup.cancel_activation_request(a.id)
            sup.cancel_activation_request(b.id)

            r = client.post("/api/groups/team/restart", headers=LOOPBACK)
            assert r.status_code == 200, r.text
            assert r.json() == {
                "name": "team",
                "restarted": [b.id],
                "skipped": [a.id],
                "failed": [],
            }
            assert sup.activation_requested_at(a.id) is None  # no activation for it
            assert sup.activation_requested_at(b.id) is not None
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, a.id)
            repo.delete_server(session, b.id)


def test_route_replaces_a_client_sent_original_host(clean_settings):
    """The built-in member's bridge forwards the group request's headers to /api/mcp,
    which builds URLs from x-mcpe-original-host. A client's copy must not get through."""

    async def echo(scope, receive, send):
        headers = [v.decode() for k, v in scope["headers"] if k == b"x-mcpe-original-host"]
        await JSONResponse({"original": headers})(scope, receive, send)

    _write_groups({"team": "*"})
    with TestClient(create_app()) as client:
        _stub_group(client, "team", inner=echo)
        r = client.post("/g/team/mcp", headers={**LOOPBACK, "x-mcpe-original-host": "evil.example"})
        assert r.json() == {"original": ["127.0.0.1"]}


def test_route_holds_its_instance_while_the_body_is_read(clean_settings, monkeypatch):
    """A swap while usage buffers the body retires the instance picked first. The
    route holds it from selection, so it isn't closed before the request reaches it,
    and the request is served by the instance whose members it was counted against."""
    from app.groups import route
    from app.groups.hub import _Counting

    async def old_app(scope, receive, send):
        await JSONResponse({"app": "old"})(scope, receive, send)

    old = _Counting(old_app)
    held = []
    _write_groups({"team": "*"})
    with TestClient(create_app()) as client:
        _stub_group(client, "team", inner=old)

        async def swap_while_reading(request, receive, mounted):
            held.append(old.active)  # a retire would wait on old.idle here
            return receive

        monkeypatch.setattr(route, "_record_group_usage", swap_while_reading)
        r = client.post("/g/team/mcp", headers=LOOPBACK, json={})
        assert r.json() == {"app": "old"} and held == [1]
        assert old.active == 0 and old.idle.is_set()


async def test_replaced_instance_finishes_its_requests_before_closing():
    """A swap must not cut off a request already running on the old instance: the
    built-in server's put_group through /g rebuilds the very group carrying it."""
    import asyncio

    from app.groups.hub import _Counting, _Instance

    release = asyncio.Event()
    closed = asyncio.Event()

    async def slow_app(scope, receive, send):
        await release.wait()

    class Runner:
        async def close(self):
            closed.set()

    hub = GroupHub()
    counting = _Counting(slow_app)
    old = _Instance(counting, Runner(), frozenset())
    hub._instances["g"] = old
    request = asyncio.create_task(counting({"type": "http"}, None, None))
    await asyncio.sleep(0)
    await hub._teardown("g")  # returns at once: the caller may be that request
    await asyncio.sleep(0)
    assert hub.app_for("g") is None and not closed.is_set()  # still serving its request
    release.set()
    await request
    await asyncio.wait_for(closed.wait(), 2)


# --- server-initiated requests through a group (issue #143) -------------------- #


def _no_signals(self):
    return nullcontext()


@asynccontextmanager
async def _client_on(app, **kwargs):
    """A fastmcp Client on the group's ASGI ``app``, served over real HTTP. (httpx's
    in-process ASGI transport only returns a response once it's complete, so a request
    the bundle pushes mid-response could never reach the client through it.)"""
    import socket

    import uvicorn
    from fastmcp import Client

    # Served from the test's own thread, so uvicorn would install its signal handlers
    # here. sse_starlette finds "the" uvicorn server through the SIGTERM handler, and
    # once that server is stopping it ends every SSE stream in the process for good:
    # stopping this one would cut off the shared upstream fixture's streams too.
    _NoSignalsServer = type("_NoSignalsServer", (uvicorn.Server,), {"capture_signals": _no_signals})
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = _NoSignalsServer(
        uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="warning")
    )
    serving = asyncio.create_task(server.serve())
    try:
        while not server.started:
            assert not serving.done(), "the group's test server didn't start"
            await asyncio.sleep(0.02)
        async with Client(f"http://127.0.0.1:{port}/mcp", **kwargs) as client:
            yield client
    finally:
        server.should_exit = True
        await serving


def _http_hub(url: str) -> GroupHub:
    from fastmcp.client.transports import StreamableHttpTransport

    return GroupHub(transport_factory=lambda _: StreamableHttpTransport(url))


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_group_member_requests_reach_the_caller_on_either_protocol(
    clean_settings, pushing_upstream_url, mode
):
    """A member's roots and elicitation requests reach the group's caller on either
    protocol: returned as an InputRequiredResult to a modern caller, pushed to a
    handshake-era one on its session (the group serves stateful HTTP for exactly this:
    a stateless request has nowhere for the caller's reply to land, which is why this
    never worked through a group before)."""
    from unittest.mock import AsyncMock

    async def elicit(message, response_type, params, context):
        return {"name": "alice"}

    with Session(get_engine()) as session:
        member = _mk_server(session, "Pusher")
    _write_groups({"all": "*"})
    hub = _http_hub(pushing_upstream_url)
    try:
        await hub.sync(_endpoints(member))
        elicited = AsyncMock(side_effect=elicit)
        async with _client_on(
            hub.app_for("all"), mode=mode, roots=["file:///alice"], elicitation_handler=elicited
        ) as client:
            where = await asyncio.wait_for(client.call_tool("pusher_where", {}), 10)
            confirm = await asyncio.wait_for(client.call_tool("pusher_confirm", {}), 10)
        assert json.loads(where.content[0].text) == ["file:///alice"]
        assert confirm.content[0].text == "accept:alice"
        assert elicited.await_count == 1
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, member.id)


async def test_group_round_trip_survives_a_membership_change_between_legs(
    clean_settings, pushing_upstream_url
):
    """A modern caller's request spans several round trips, and the group's membership
    can change between two of them. The change lands in place, on the same instance,
    so the retry still finds the parked request."""
    from mcp.types import InputRequiredResult, ListRootsResult, Root

    with Session(get_engine()) as session:
        member = _mk_server(session, "Pusher")
        other = _mk_server(session, "Other")
    _write_groups({"all": "*"})
    hub = _http_hub(pushing_upstream_url)
    try:
        await hub.sync(_endpoints(member))
        before = hub.app_for("all")
        async with _client_on(before, roots=["file:///alice"]) as client:
            first = await client.session.call_tool(
                "pusher_where", {}, allow_input_required=True
            )
            assert isinstance(first, InputRequiredResult)
            (key,) = first.input_requests
            await hub.sync(_endpoints(member, other))  # a new member joins
            assert hub.app_for("all") is before  # in place: no new instance
        async with _client_on(hub.app_for("all"), roots=["file:///alice"]) as client:
            final = await asyncio.wait_for(
                client.session.call_tool(
                    "pusher_where",
                    {},
                    allow_input_required=True,
                    input_responses={key: ListRootsResult(roots=[Root(uri="file:///alice")])},
                    request_state=first.request_state,
                ),
                10,
            )
        assert json.loads(final.content[0].text) == ["file:///alice"]
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, member.id)
            repo.delete_server(session, other.id)


async def test_group_progress_after_a_round_trip_reaches_the_live_leg(
    clean_settings, pushing_upstream_url
):
    """Progress a member reports after asking the caller something belongs to the leg
    that's live then, not to the first one, which has already returned."""
    with Session(get_engine()) as session:
        member = _mk_server(session, "Pusher")
    _write_groups({"all": "*"})
    hub = _http_hub(pushing_upstream_url)
    progress = []

    async def on_progress(value, total, message):
        progress.append((value, total))

    try:
        await hub.sync(_endpoints(member))
        async with _client_on(hub.app_for("all"), roots=["file:///alice"]) as client:
            result = await asyncio.wait_for(
                client.call_tool_mcp(
                    "pusher_roots_then_progress", {}, progress_handler=on_progress
                ),
                10,
            )
        assert json.loads(result.content[0].text) == ["file:///alice"]
        assert progress == [(1, 2)]
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, member.id)


async def test_group_member_resource_and_prompt_requests_reach_a_modern_caller(
    clean_settings, pushing_upstream_url
):
    """A member that asks for roots while a resource is read or a prompt is rendered
    reaches the group's modern caller too."""
    with Session(get_engine()) as session:
        member = _mk_server(session, "Pusher")
    _write_groups({"all": "*"})
    hub = _http_hub(pushing_upstream_url)
    try:
        await hub.sync(_endpoints(member))
        async with _client_on(hub.app_for("all"), roots=["file:///alice"]) as client:
            (resource,) = await client.list_resources()
            contents = await asyncio.wait_for(client.read_resource(resource.uri), 10)
            prompt = await asyncio.wait_for(client.get_prompt("pusher_roots_prompt"), 10)
        assert json.loads(contents[0].text) == ["file:///alice"]
        assert json.loads(prompt.messages[0].content.text) == ["file:///alice"]
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, member.id)


async def test_group_round_trip_ends_when_its_member_leaves(clean_settings, pushing_upstream_url):
    """A request parked on a member the group then drops (it left, or the anti-downgrade
    rule now excludes it) can't resume; the retry is told to send the request again,
    against the current membership. Deleting the group ends what's still parked there
    too."""
    from mcp.types import InputRequiredResult, ListRootsResult, Root

    with Session(get_engine()) as session:
        member = _mk_server(session, "Pusher")
        other = _mk_server(session, "Other")
    _write_groups({"all": "*"})
    hub = _http_hub(pushing_upstream_url)
    try:
        await hub.sync(_endpoints(member))
        async with _client_on(hub.app_for("all"), roots=["file:///alice"]) as client:
            first = await client.session.call_tool(
                "pusher_where", {}, allow_input_required=True
            )
            assert isinstance(first, InputRequiredResult)
            (key,) = first.input_requests
        await hub.sync(_endpoints(other))  # the member leaves the group
        async with _client_on(hub.app_for("all"), roots=["file:///alice"]) as client:
            retry = await asyncio.wait_for(
                client.session.call_tool(
                    "pusher_where",
                    {},
                    allow_input_required=True,
                    input_responses={key: ListRootsResult(roots=[Root(uri="file:///alice")])},
                    request_state=first.request_state,
                ),
                10,
            )
        assert retry.is_error and "has ended" in retry.content[0].text

        async with _client_on(hub.app_for("all"), roots=["file:///alice"]) as client:
            parked = await client.session.call_tool(
                "other_where", {}, allow_input_required=True
            )
            assert isinstance(parked, InputRequiredResult)
        assert hub._parked["all"]
        _write_groups({})
        await hub.sync(_endpoints(other))  # the group is deleted
        assert "all" not in hub._parked

        # close() (shutdown, or after a failed sync) ends what's parked too.
        _write_groups({"all": "*"})
        await hub.sync(_endpoints(other))
        async with _client_on(hub.app_for("all"), roots=["file:///alice"]) as client:
            await client.session.call_tool("other_where", {}, allow_input_required=True)
        (turn,) = hub._parked["all"].values()
        await hub.close()
        assert turn.closed and hub._parked == {}
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, member.id)
            repo.delete_server(session, other.id)


async def test_group_session_survives_membership_changes(clean_settings, pushing_upstream_url):
    """A handshake-era client's session outlives the group's membership changes (a
    member starting, stopping or idling), and sees each one at once: a member that's
    gone is gone for it, and its pushed requests still reach it afterwards."""
    from fastmcp.exceptions import ToolError

    with Session(get_engine()) as session:
        member = _mk_server(session, "Pusher")
        other = _mk_server(session, "Other")
    _write_groups({"all": "*"})
    hub = _http_hub(pushing_upstream_url)
    try:
        await hub.sync(_endpoints(member))
        async with _client_on(
            hub.app_for("all"), mode="legacy", roots=["file:///alice"]
        ) as client:
            session_id = client.transport.get_session_id()
            assert session_id
            await hub.sync(_endpoints(member, other))  # a member joins
            assert "other_where" in {t.name for t in await client.list_tools()}
            await hub.sync(_endpoints(other))  # and one leaves
            names = {t.name for t in await client.list_tools()}
            assert "other_where" in names and "pusher_where" not in names
            with pytest.raises(ToolError):
                await client.call_tool("pusher_where", {})
            where = await asyncio.wait_for(client.call_tool("other_where", {}), 10)
            assert json.loads(where.content[0].text) == ["file:///alice"]
            assert client.transport.get_session_id() == session_id
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, member.id)
            repo.delete_server(session, other.id)



class _SlowFailingTransport(FastMCPTransport):
    """A member whose listing takes a moment and then fails, like a bridge stopping."""

    def __init__(self):
        super().__init__(FastMCP("stopping"))

    def connect_session(self, **kwargs):
        @asynccontextmanager
        async def session():
            await asyncio.sleep(0.2)
            raise ConnectionError("connection refused (bridge stopped)")
            yield  # pragma: no cover

        return session()


async def test_membership_change_leaves_requests_in_flight_on_their_snapshot(clean_settings):
    """A request already listing the group keeps the membership it started with. A
    member removed meanwhile, whose listing then fails, is skipped as a failing member
    always is, instead of failing the whole request (FastMCP's aggregate re-indexes
    its provider list after awaiting, so shrinking a live one raised IndexError)."""
    with Session(get_engine()) as session:
        member = _mk_server(session, "Stopping")
    _write_groups({"all": "*"})
    hub = GroupHub(transport_factory=lambda _: _SlowFailingTransport())
    try:
        await hub.sync(_endpoints(member))
        bundle = hub._instances["all"].bundle
        listing = asyncio.create_task(bundle.list_tools())
        await asyncio.sleep(0.05)  # the listing is now awaiting the member
        await hub.sync(_endpoints())  # and the member is removed under it
        assert await asyncio.wait_for(listing, 5) == []
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, member.id)


async def test_membership_changes_release_what_they_replace(clean_settings):
    """A long-running group whose members come and go must not accumulate them: each
    membership change releases the one it replaces, so nothing grows with churn."""
    import gc
    import weakref

    with Session(get_engine()) as session:
        a = _mk_server(session, "Alpha")
        b = _mk_server(session, "Beta")
    _write_groups({"all": "*"})
    hub = _hub_for({"up-alpha": _make_upstream("alpha", "hello"),
                    "up-beta": _make_upstream("beta", "world")})
    try:
        await hub.sync(_endpoints(a))
        instance = hub._instances["all"]
        (scope,) = instance.bundle._extension_scopes
        retained = len(scope.stack._exit_callbacks)
        first = weakref.ref(instance.bundle.providers[instance.slot])
        for _ in range(10):
            await hub.sync(_endpoints(a, b))
            await hub.sync(_endpoints(a))
        gc.collect()
        assert first() is None  # the replaced membership is gone
        assert len(scope.stack._exit_callbacks) == retained  # and nothing piled up
        assert await _list_tool_names(hub.app_for("all")) == ["alpha_hello"]
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, a.id)
            repo.delete_server(session, b.id)


async def test_turn_that_parks_after_its_member_left_cannot_resume(
    clean_settings, pushing_upstream_url
):
    """A member removed while its tool is still running, before it asks the caller
    anything, can't answer through the group either: when it then asks and the turn
    parks, the retry is refused, since the group no longer mounts it."""
    from mcp.types import InputRequiredResult, ListRootsResult, Root

    with Session(get_engine()) as session:
        member = _mk_server(session, "Pusher")
    _write_groups({"all": "*"})
    hub = _http_hub(pushing_upstream_url)
    try:
        await hub.sync(_endpoints(member))
        async with _client_on(hub.app_for("all"), roots=["file:///alice"]) as client:
            call = asyncio.create_task(
                client.session.call_tool(
                    "pusher_slow_where", {"delay": 0.5}, allow_input_required=True
                )
            )
            await asyncio.sleep(0.2)  # running, not yet asking
            await hub.sync(_endpoints())  # the member leaves
            first = await asyncio.wait_for(call, 10)
            assert isinstance(first, InputRequiredResult)  # it parked afterwards
            (key,) = first.input_requests
            retry = await asyncio.wait_for(
                client.session.call_tool(
                    "pusher_slow_where",
                    {"delay": 0.5},
                    allow_input_required=True,
                    input_responses={key: ListRootsResult(roots=[Root(uri="file:///alice")])},
                    request_state=first.request_state,
                ),
                10,
            )
        assert retry.is_error and "has ended" in retry.content[0].text
        assert hub._parked["all"] == {}
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, member.id)


class _Supervisor(SimpleNamespace):
    """_endpoints plus the in-flight bookkeeping a parked turn's hold writes to."""

    def __init__(self, *servers):
        super().__init__(
            running_endpoints=_endpoints(*servers).running_endpoints, in_flight={}
        )

    def request_started(self, server_id):
        self.in_flight[server_id] = self.in_flight.get(server_id, 0) + 1

    def request_finished(self, server_id):
        self.in_flight[server_id] -= 1


async def test_parked_turn_holds_its_members_awake(clean_settings, pushing_upstream_url):
    """While a modern caller's request waits on its answer, no HTTP request is open,
    so the idle sweep would see its member as idle and could stop it under the turn.
    The turn holds the members it reached in flight until it resumes."""
    from mcp.types import InputRequiredResult, ListRootsResult, Root

    with Session(get_engine()) as session:
        member = _mk_server(session, "Pusher")
        other = _mk_server(session, "Other")
    _write_groups({"all": "*"})
    hub = _http_hub(pushing_upstream_url)
    supervisor = _Supervisor(member, other)
    try:
        await hub.sync(supervisor)
        async with _client_on(hub.app_for("all"), roots=["file:///alice"]) as client:
            first = await client.session.call_tool(
                "pusher_where", {}, allow_input_required=True
            )
            assert isinstance(first, InputRequiredResult)
            # parked: held for the member it reached, not for the one it didn't
            assert supervisor.in_flight == {member.id: 1}
            (key,) = first.input_requests
            final = await asyncio.wait_for(
                client.session.call_tool(
                    "pusher_where",
                    {},
                    allow_input_required=True,
                    input_responses={key: ListRootsResult(roots=[Root(uri="file:///alice")])},
                    request_state=first.request_state,
                ),
                10,
            )
        assert json.loads(final.content[0].text) == ["file:///alice"]
        assert supervisor.in_flight == {member.id: 0}  # let go once it resumed
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, member.id)
            repo.delete_server(session, other.id)


async def test_ended_parked_turn_lets_its_members_go(clean_settings, pushing_upstream_url):
    from mcp.types import InputRequiredResult

    with Session(get_engine()) as session:
        member = _mk_server(session, "Pusher")
    _write_groups({"all": "*"})
    hub = _http_hub(pushing_upstream_url)
    supervisor = _Supervisor(member)
    try:
        await hub.sync(supervisor)
        async with _client_on(hub.app_for("all"), roots=["file:///alice"]) as client:
            first = await client.session.call_tool(
                "pusher_where", {}, allow_input_required=True
            )
            assert isinstance(first, InputRequiredResult)
        assert supervisor.in_flight == {member.id: 1}
        for turn in list(hub._parked["all"].values()):
            turn.end()  # what the TTL does to a caller that never retries
        assert supervisor.in_flight == {member.id: 0}
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, member.id)


async def test_membership_change_announces_list_changed_to_handshake_sessions(
    clean_settings, pushing_upstream_url
):
    """A handshake-era session hears about a membership change on its standalone
    stream, as the listChanged the bundle advertises promises."""
    with Session(get_engine()) as session:
        member = _mk_server(session, "Pusher")
        other = _mk_server(session, "Other")
    _write_groups({"all": "*"})
    hub = _http_hub(pushing_upstream_url)
    heard: list[str] = []
    changed = asyncio.Event()

    async def on_message(message):
        method = getattr(message, "method", None)
        if method and method.endswith("list_changed"):
            heard.append(method)
            if len(heard) == 3:
                changed.set()

    try:
        await hub.sync(_endpoints(member))
        async with _client_on(
            hub.app_for("all"), mode="legacy", message_handler=on_message
        ) as client:
            caps = client.initialize_result.capabilities
            assert caps.tools.list_changed
            await client.list_tools()
            await asyncio.sleep(0.2)  # the standalone stream is open
            # The SDK's ServerSession is a facade per request, so the hub must hold the
            # Connection behind it. (Here a context variable copied into a long-lived
            # task happens to keep the last facade alive, which is why this is checked
            # directly rather than left to the announcement below.)
            from mcp.server.connection import Connection

            gc.collect()
            (tracked,) = hub._instances["all"].sessions.connections
            assert isinstance(tracked, Connection)
            await hub.sync(_endpoints(member, other))
            await asyncio.wait_for(changed.wait(), 10)
        assert sorted(heard) == [
            "notifications/prompts/list_changed",
            "notifications/resources/list_changed",
            "notifications/tools/list_changed",
        ]
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, member.id)
            repo.delete_server(session, other.id)


async def test_membership_change_reaches_modern_listeners(clean_settings, pushing_upstream_url):
    """A 2026-07-28 caller has no standing stream; it hears about membership changes on
    subscriptions/listen, which the bundle serves (and so advertises listChanged)."""
    from mcp.client.subscriptions import listen
    from mcp.shared.subscriptions import ToolsListChanged

    with Session(get_engine()) as session:
        member = _mk_server(session, "Pusher")
        other = _mk_server(session, "Other")
    _write_groups({"all": "*"})
    hub = _http_hub(pushing_upstream_url)
    try:
        await hub.sync(_endpoints(member))
        async with _client_on(hub.app_for("all")) as client:
            assert client.server_capabilities.tools.list_changed
            async with listen(client.session, tools_list_changed=True) as sub:
                await hub.sync(_endpoints(member, other))
                event = await asyncio.wait_for(anext(aiter(sub)), 10)
            assert isinstance(event, ToolsListChanged)
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, member.id)
            repo.delete_server(session, other.id)


async def test_turn_that_parks_after_its_group_was_torn_down_does_not_wait(
    clean_settings, pushing_upstream_url
):
    """A request still running on an instance a teardown retired can't park: no retry
    would find it in the detached table. Its input request is refused instead, so the
    call finishes, and nothing is held awake for it."""
    from mcp.types import InputRequiredResult

    with Session(get_engine()) as session:
        member = _mk_server(session, "Pusher")
    _write_groups({"all": "*"})
    hub = _http_hub(pushing_upstream_url)
    supervisor = _Supervisor(member)
    try:
        await hub.sync(supervisor)

        async def current(scope, receive, send):  # routes like GroupDispatch does
            await hub.app_for("all")(scope, receive, send)

        async with _client_on(current, roots=["file:///alice"]) as client:
            call = asyncio.create_task(
                client.session.call_tool(
                    "pusher_slow_where", {"delay": 0.5}, allow_input_required=True
                )
            )
            await asyncio.sleep(0.2)  # running, not yet asking
            async with hub._lock:
                await hub._teardown("all")
            await hub.sync(supervisor)  # rebuilt, for whatever the client sends next
            result = await asyncio.wait_for(call, 10)
        assert not isinstance(result, InputRequiredResult)
        assert supervisor.in_flight == {}  # never parked, so never held
    finally:
        await hub.close()
        with Session(get_engine()) as session:
            repo.delete_server(session, member.id)


async def test_a_members_tool_alias_answers_through_the_group(clean_settings):
    """A member's alias is never listed, so the group can't find it in the member's tool
    list; the hub resolves it from the member's own overrides, and rebuilds the group
    when they change."""
    with Session(get_engine()) as session:
        a = _mk_server(session, "Aliased", tool_overrides={"t": {"aliases": ["old_t"]}})
    _write_groups({"g": "*"})
    hub = _hub_for({"up-aliased": _make_upstream("s", "t")})
    try:
        sup = _endpoints(a)
        await hub.sync(sup)
        app = hub.app_for("g")
        assert await _list_tool_names(app) == [f"{a.slug}_t"]
        _, sid = await _rpc(app, "initialize", _INIT_PARAMS)
        payload, _ = await _rpc(
            app, "tools/call", {"name": f"{a.slug}_old_t", "arguments": {"q": "x"}}, sid
        )
        assert payload["result"]["content"][0]["text"] == "s:x", payload

        # A changed alias set rebuilds the group's members, so the new name answers.
        with Session(get_engine()) as session:
            service.update_server(
                session, a.id, {"tool_overrides": {"t": {"aliases": ["newer_t"]}}}
            )
        await hub.sync(sup)
        app = hub.app_for("g")
        _, sid = await _rpc(app, "initialize", _INIT_PARAMS)
        payload, _ = await _rpc(
            app, "tools/call", {"name": f"{a.slug}_newer_t", "arguments": {"q": "y"}}, sid
        )
        assert payload["result"]["content"][0]["text"] == "s:y", payload
        await hub.close()
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, a.id)


async def test_a_member_alias_never_reaches_a_tool_renamed_onto_its_sources_name():
    """The group's alias lookup checks identity too: when the alias's source is gone and
    another tool is listed under its name (renamed onto it), the alias is refused."""
    from fastmcp.tools import Tool as _Tool

    from app.bridge.host import UPSTREAM_META_KEY
    from app.groups.hub import _MemberAliases

    other = _Tool(name="b", parameters={"type": "object"},
                  meta={UPSTREAM_META_KEY: {"name": "a"}})

    async def call_next(name, version=None):
        return other if name == "b" else None

    transform = _MemberAliases((("old_b", "b", None),))
    assert await transform.get_tool("old_b", call_next) is None
    # The genuine tool under its own name still resolves.
    genuine = _Tool(name="b", parameters={"type": "object"})

    async def call_genuine(name, version=None):
        return genuine if name == "b" else None

    assert await transform.get_tool("old_b", call_genuine) is genuine
