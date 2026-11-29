"""Personal account access at the HTTP edge and owner transfer through the control API."""

from contextlib import asynccontextmanager

import pytest
from test_ownership import _bearer, _reset, _setup

pytest_plugins = ("test_account_setup",)


def test_personal_endpoint_requires_an_owner_credential_even_when_open(client, built):
    server = client.get(built.removesuffix("/account-setup")).raise_for_status().json()
    result = client.post(
        f"/s/{server['slug']}/mcp",
        headers={"authorization": ""},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert result.status_code == 401


def mint(client, caller, scope):
    return (
        client.post(
            "/api/tokens", headers=caller, json={"name": "Endpoint", "scope": scope}
        )
        .raise_for_status()
        .json()["token"]
    )


@asynccontextmanager
async def stdio_group(servers):
    """Use the real group HTTP stack with fixture processes in place of TCP bridges."""
    from types import SimpleNamespace
    from urllib.parse import urlsplit

    from app.config import get_settings
    from app.groups.hub import GroupHub
    from app.groups.route import GroupDispatch
    from fastmcp.client.transports import StdioTransport
    from starlette.applications import Starlette
    from starlette.routing import Mount
    from test_groups import _endpoints

    hosts = {"up-" + s["slug"]: s for s in servers}

    def upstream(url):
        server = hosts[urlsplit(url).hostname]
        return StdioTransport(
            command=server["command"],
            args=server["args"],
            cwd=get_settings().data_dir / "repos" / server["id"],
            env=server["env"],
        )

    hub = GroupHub(upstream)
    gateway = Starlette(routes=[Mount("/g", app=GroupDispatch(hub))])
    gateway.state.supervisor = _endpoints(*(SimpleNamespace(**s) for s in servers))
    try:
        await hub.sync(gateway.state.supervisor)
        yield gateway
    finally:
        await hub.close()


@pytest.mark.parametrize("desktop", ["unowned"], indirect=True)
def test_assign_then_mint_owner_token_for_direct_and_group_reads(
    client, desktop, monkeypatch
):
    from unittest.mock import patch

    import httpx
    from app.config import get_settings
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport
    from fastmcp.server import create_proxy

    url = desktop.removesuffix("/account-setup")
    sid = client.get(url).raise_for_status().json()["id"]
    historical = mint(client, {}, sid)
    admin = _bearer(mint(client, {}, "control"))
    try:
        user = (
            client.post(
                "/api/users",
                json={
                    "name": "List owner",
                    "role": "member",
                    "local_runners": True,
                },
            )
            .raise_for_status()
            .json()
        )
        credential = (
            client.post(f"/api/users/{user['id']}/credentials")
            .raise_for_status()
            .json()
        )
        member = _bearer(credential["token"])
        client.patch(
            "/api/settings", headers=admin, json={"control_plane_auth": "always"}
        ).raise_for_status()
        client.patch(
            url, headers=admin, json={"owner_id": user["id"]}
        ).raise_for_status()
        client.post(desktop + "/build", headers=member).raise_for_status()
        client.post(desktop + "/login", headers=member).raise_for_status()
        token = mint(client, member, sid)
        credentials = client.get("/api/tokens", headers=admin).raise_for_status().json()
        issuers = {c["prefix"]: c["user_id"] for c in credentials if c["scope"] == sid}
        assert issuers[historical[:12]] is None
        assert issuers[token[:12]] == user["id"]
        server = client.get(url, headers=member).raise_for_status().json()
        client.put(
            "/api/groups/lab", headers=admin, json={"members": [sid]}
        ).raise_for_status()
        group_token = mint(client, admin, "group:lab")
        client.patch(
            "/api/settings", headers=admin, json={"default_auth_provider": "bearer"}
        ).raise_for_status()
        path = f"/s/{server['slug']}/mcp"
        assert (
            client.post(path, headers=_bearer(historical), json={}).status_code == 403
        )

        # Only the bridge's loopback socket is replaced. Both HTTP MCP routes
        # dispatch to the signed-in CLI fixture through actual stdio transports.
        transport = StdioTransport(
            command=server["command"],
            args=server["args"],
            env=server["env"],
            cwd=get_settings().data_dir / "repos" / sid,
        )
        bridge = create_proxy(Client(transport)).http_app(stateless_http=True)
        monkeypatch.setattr(
            client.app.state.supervisor, "endpoint", lambda slug: ("127.0.0.1", 49100)
        )

        async def reads():
            async with (
                bridge.router.lifespan_context(bridge),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge)) as http,
                stdio_group([server]) as gateway,
            ):
                with patch.dict(client.app.state._state, http=http):
                    direct = await tool_result(client.app, path, "lists", token)
                assert (
                    not direct.is_error
                    and "Fixture owner list" in direct.content[0].text
                )
                grouped = server["slug"] + "_lists"
                for proof in (None, historical):
                    assert (
                        await tool_result(
                            gateway, "/g/lab/mcp", grouped, group_token, proof
                        )
                    ).is_error
                allowed = await tool_result(
                    gateway, "/g/lab/mcp", grouped, group_token, token
                )
                assert (
                    not allowed.is_error
                    and "Fixture owner list" in allowed.content[0].text
                )

        client.portal.call(reads)
    finally:
        client.patch(
            "/api/settings", headers=admin, json={"default_auth_provider": "none"}
        )
        client.delete("/api/groups/lab", headers=admin)
        _reset()


async def group_read(gateway, slug, group_token, owner_token=None):
    return await read_tool(
        gateway, "/g/lab/mcp", f"{slug}_lists", group_token, owner_token
    )


async def read_tool(gateway, path, tool, token, owner_token=None):
    result = await tool_result(gateway, path, tool, token, owner_token)
    return result.content


async def tool_result(gateway, path, tool, token, owner_token=None):
    import httpx2
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    headers = {"authorization": f"Bearer {token}"}
    if owner_token:
        headers["x-mcpe-owner-token"] = owner_token
    transport = StreamableHttpTransport(
        "http://127.0.0.1" + path,
        headers=headers,
        httpx_client_factory=lambda **kwargs: httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=gateway), **kwargs
        ),
    )
    async with Client(transport) as session:
        return await session.call_tool(tool, {}, raise_on_error=False)


def test_transfer_disconnects_the_old_profile_before_giving_access(client, built):
    import asyncio

    from test_account_setup import read_lists

    server_url = built.removesuffix("/account-setup")
    client.post(built + "/login").raise_for_status()
    try:
        admin, member, uid = _setup(client, local_runners=True)
        client.headers.update(admin)
        client.patch(server_url, json={"owner_id": uid}).raise_for_status()
        assert asyncio.run(read_lists(client, built)).is_error
        assert (
            client.post(built + "/verify", headers=member).json()["state"]
            == "sign-in-required"
        )
    finally:
        _reset()


def wait_for_file(path):
    import time

    deadline = time.monotonic() + 5
    while not path.exists():
        assert time.monotonic() < deadline, f"setup CLI did not reach {path.name}"
        time.sleep(0.01)


def test_transfer_ends_active_signin(client, built, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    server_url = built.removesuffix("/account-setup")
    marker = tmp_path / "login-active"
    monkeypatch.setenv("FIXTURE_LOGIN_MARKER", str(marker))
    try:
        admin, _, uid = _setup(client, local_runners=True)
        with ThreadPoolExecutor() as pool:
            login = pool.submit(client.post, built + "/login")
            try:
                wait_for_file(marker)
                client.patch(
                    server_url, headers=admin, json={"owner_id": uid}
                ).raise_for_status()
                assert login.result(timeout=1).status_code == 409
            finally:
                marker.unlink(missing_ok=True)
    finally:
        _reset()


@pytest.fixture
def owners(client, desktop):
    """Both callers request the profile 'home' on the same installed provider."""
    source = (
        client.get(desktop.removesuffix("/account-setup")).raise_for_status().json()
    )
    spec = {
        key: source[key]
        for key in (
            "runner",
            "command",
            "args",
            "repo_url",
            "repo_ref",
            "post_clone_script",
        )
    }
    admin, mel, _ = _setup(client, local_runners=True)
    client.headers.update(admin)
    try:
        uid = (
            client.post(
                "/api/users",
                json={"name": "Sam", "role": "member", "local_runners": True},
            )
            .raise_for_status()
            .json()["id"]
        )
        sam = _bearer(
            client.post(f"/api/users/{uid}/credentials")
            .raise_for_status()
            .json()["token"]
        )
        accounts = []
        for name, caller in (("Mel", mel), ("Sam", sam)):
            server = (
                client.post(
                    "/api/servers",
                    headers=caller,
                    json={
                        **spec,
                        "name": name,
                        "env": {
                            "LISTS_PROFILE": "home",
                            "FIXTURE_LIST_NAME": f"{name}'s list",
                        },
                    },
                )
                .raise_for_status()
                .json()
            )
            url = f"/api/servers/{server['id']}"
            for action in ("build", "login"):
                client.post(
                    f"{url}/account-setup/{action}", headers=caller
                ).raise_for_status()
            accounts.append(
                (client.get(url).json(), caller, mint(client, caller, server["id"]))
            )
        client.put(
            "/api/groups/lab",
            json={"members": [server["id"] for server, _, _ in accounts]},
        ).raise_for_status()
        yield accounts, mint(client, admin, "group:lab")
    finally:
        client.delete("/api/groups/lab")
        _reset()


def test_two_owners_can_read_only_their_own_group_lists(client, owners):
    import asyncio

    accounts, group_token = owners

    async def reads():
        async with stdio_group([s for s, _, _ in accounts]) as gateway:
            for i, (server, _, token) in enumerate(accounts):
                own = await group_read(gateway, server["slug"], group_token, token)
                assert server["name"] + "'s list" in own[0].text
                other = await group_read(
                    gateway, server["slug"], group_token, accounts[1 - i][2]
                )
                assert server["name"] + "'s list" not in other[0].text

    asyncio.run(reads())


def test_managed_personal_endpoints_and_running_transfer(
    client, owners, monkeypatch, tmp_path
):
    """Host qualification with actual supervisor processes and both HTTP MCP routes."""
    import socket
    import sys
    import time
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path

    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 0))
        except PermissionError:
            pytest.skip("Managed bridge requires host loopback")
    accounts, group_token = owners
    client.patch(
        "/api/settings", json={"default_auth_provider": "bearer"}
    ).raise_for_status()

    def ready(server):
        deadline = time.monotonic() + 60
        while True:
            row = client.get(f"/api/servers/{server['id']}").raise_for_status().json()
            if row["state"] == "running":
                return
            assert row["state"] != "failed" and time.monotonic() < deadline, row[
                "last_error"
            ]
            time.sleep(0.1)

    def call(path, name, token, owner=None):
        return client.portal.call(read_tool, client.app, path, name, token, owner)[
            0
        ].text

    ordinary = (
        client.post(
            "/api/servers",
            json={
                "name": "ordinary",
                "runner": "command",
                "command": sys.executable,
                "args": [
                    str(
                        Path(__file__).with_name("account_setup_fixtures")
                        / "memory_peer.py"
                    )
                ],
            },
        )
        .raise_for_status()
        .json()
    )
    try:
        for server, caller, _ in accounts:
            client.post(
                f"/api/servers/{server['id']}/account-setup/start", headers=caller
            ).raise_for_status()
        client.post(f"/api/servers/{ordinary['id']}/enable").raise_for_status()
        for server in [ordinary, *(s for s, _, _ in accounts)]:
            ready(server)
        client.put(
            "/api/groups/lab",
            json={"members": [ordinary["id"], *(s["id"] for s, _, _ in accounts)]},
        ).raise_for_status()
        assert call("/g/lab/mcp", "ordinary_device_code", group_token) == "TEST-3456"
        for i, (server, _, token) in enumerate(accounts):
            path = f"/s/{server['slug']}/mcp"
            expected = server["name"] + "'s list"
            assert expected in call(path, "lists", token)
            assert (
                client.post(
                    path, headers=_bearer(accounts[1 - i][2]), json={}
                ).status_code
                == 403
            )
            name = server["slug"] + "_lists"
            assert expected in call("/g/lab/mcp", name, group_token, token)
            assert expected not in call("/g/lab/mcp", name, group_token)
            assert expected not in call(
                "/g/lab/mcp", name, group_token, accounts[1 - i][2]
            )
        (mel, _, mel_token), (sam, sam_caller, _) = accounts
        url = f"/api/servers/{mel['id']}"
        path = f"/s/{mel['slug']}/mcp"
        marker = tmp_path / "logout-active"
        monkeypatch.setenv("FIXTURE_LOGOUT_MARKER", str(marker))
        with ThreadPoolExecutor() as pool:
            transfer = pool.submit(
                client.patch, url, json={"owner_id": sam["owner_id"]}
            )
            try:
                wait_for_file(marker)
                row = client.get(url).raise_for_status().json()
                assert row["owner_id"] == mel["owner_id"] and row["state"] != "running"
                assert (
                    client.post(path, headers=_bearer(mel_token), json={}).status_code
                    == 409
                )
                assert "Mel's list" not in call(
                    "/g/lab/mcp", mel["slug"] + "_lists", group_token, mel_token
                )
            finally:
                marker.unlink(missing_ok=True)
            assert transfer.result().raise_for_status().json()["enabled"] is False
        assert (
            client.post(url + "/account-setup/start", headers=sam_caller).status_code
            == 409
        )
        assert (
            client.post(url + "/account-setup/verify", headers=sam_caller).json()[
                "state"
            ]
            == "sign-in-required"
        )
        # Exercise a fresh process with the new owner's route credential before
        # and after their first sign-in. Both requests reach the actual lists tool.
        new_token = mint(client, sam_caller, mel["id"])
        new_env = client.get(url, headers=sam_caller).raise_for_status().json()["env"]
        client.patch(url, headers=sam_caller, json={
            "env": {**new_env, "FIXTURE_LIST_NAME": "New owner's list"}
        }).raise_for_status()
        client.post(url + "/enable", headers=sam_caller).raise_for_status()
        ready(mel)
        client.put("/api/groups/lab", json={"members": [mel["id"], sam["id"]]}).raise_for_status()
        grouped_name = mel["slug"] + "_lists"
        for target in ((path, "lists", new_token), ("/g/lab/mcp", grouped_name, group_token, new_token)):
            result = client.portal.call(tool_result, client.app, *target)
            assert result.is_error
        client.post(url + "/account-setup/login", headers=sam_caller).raise_for_status()
        assert "New owner's list" in call(path, "lists", new_token)
        assert "New owner's list" in call("/g/lab/mcp", grouped_name, group_token, new_token)
    finally:
        for server in [ordinary, *(s for s, _, _ in accounts)]:
            client.post(f"/api/servers/{server['id']}/disable")
        client.patch("/api/settings", json={"default_auth_provider": "none"})


def test_disconnect_reports_local_result_and_unconfirmed_revocation(client, built):
    client.post(built + "/login").raise_for_status()
    result = client.post(built + "/disconnect").raise_for_status().json()
    assert (
        result.get("remedy")
        == "Disconnected on this machine. Upstream revocation is unconfirmed."
    )


def test_personal_endpoint_refuses_a_restored_profile_from_a_previous_owner(
    client, built
):
    url = built.removesuffix("/account-setup")
    old_env = client.get(url).raise_for_status().json()["env"]
    try:
        admin, member, uid = _setup(client, local_runners=True)
        server = (
            client.patch(url, headers=admin, json={"owner_id": uid})
            .raise_for_status()
            .json()
        )
        token = mint(client, member, server["id"])
        client.patch(url, headers=admin, json={"env": old_env}).raise_for_status()
        result = client.post(
            f"/s/{server['slug']}/mcp", headers=_bearer(token), json={}
        )
        assert result.status_code == 403
    finally:
        _reset()


def test_upload_started_by_former_owner_is_refused_at_dispatch(client, built):
    import asyncio

    import httpx
    from test_proxy import _point_proxy_at_upstream

    url = built.removesuffix("/account-setup")
    try:
        admin, mel, uid = _setup(client, local_runners=True)
        server = (
            client.patch(url, headers=admin, json={"owner_id": uid})
            .raise_for_status()
            .json()
        )
        token = mint(client, mel, server["id"])
        _point_proxy_at_upstream(client)

        async def crossing():
            reading, release = asyncio.Event(), asyncio.Event()

            async def upload():
                reading.set()
                await release.wait()
                yield b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}'

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=client.app),
                base_url="http://127.0.0.1",
            ) as peer:
                pending = asyncio.create_task(
                    peer.post(
                        f"/s/{server['slug']}/mcp",
                        headers=_bearer(token),
                        content=upload(),
                    )
                )
                try:
                    await asyncio.wait_for(reading.wait(), 3)
                    (
                        await peer.patch(url, headers=admin, json={"owner_id": None})
                    ).raise_for_status()
                finally:
                    release.set()
                return (await pending).status_code

        assert client.portal.call(crossing) == 403
    finally:
        _reset()


@pytest.mark.parametrize(
    "rejected", [False, True], ids=["authenticated", "upstream-rejected"]
)
def test_transfer_keeps_owner_when_logout_leaves_local_session(
    client, built, monkeypatch, rejected
):
    url = built.removesuffix("/account-setup")
    client.post(built + "/login").raise_for_status()
    old_owner = client.get(url).raise_for_status().json()["owner_id"]
    monkeypatch.setenv("FIXTURE_LOGOUT_RETAINS_SESSION", "1")
    if rejected:
        monkeypatch.setenv("FIXTURE_STATUS_REJECTED", "1")
    try:
        admin, _, uid = _setup(client, local_runners=True)
        handoff = client.patch(url, headers=admin, json={"owner_id": uid})
        assert handoff.status_code == 409
        assert client.get(url, headers=admin).json()["owner_id"] == old_owner
    finally:
        _reset()


def test_editing_restored_setup_preserves_its_owner_gate(client, built):
    saved = client.get(built.removesuffix("/account-setup")).raise_for_status().json()
    restored = (
        client.post(
            "/api/servers",
            json={
                "name": "Restored configuration",
                "command": saved["command"],
                "runner": saved["runner"],
                "env": saved["env"],
            },
        )
        .raise_for_status()
        .json()
    )
    client.patch(f"/api/servers/{restored['id']}", json={"env": {}}).raise_for_status()
    assert client.post(f"/s/{restored['slug']}/mcp", headers={"authorization": ""}, json={}).status_code == 401


def test_group_stops_dispatching_to_a_retired_member_before_next_sync(client):
    import asyncio
    from types import SimpleNamespace

    from app.groups.hub import GroupHub
    from app.groups.route import GroupDispatch
    from fastmcp import FastMCP
    from fastmcp.client.transports import FastMCPTransport
    from starlette.applications import Starlette
    from starlette.routing import Mount
    from test_groups import _endpoints

    server = (
        client.post("/api/servers", json={"name": "Retiring member", "command": "echo"})
        .raise_for_status()
        .json()
    )
    client.put("/api/groups/lab", json={"members": [server["id"]]}).raise_for_status()
    token = mint(client, {}, "group:lab")
    peer = FastMCP("Synthetic member")

    @peer.tool
    def lists() -> str:
        return "Member response"

    async def read_after_retirement():
        endpoints = _endpoints(SimpleNamespace(**server))
        hub = GroupHub(lambda _: FastMCPTransport(peer))
        gateway = Starlette(routes=[Mount("/g", app=GroupDispatch(hub))])
        gateway.state.supervisor = endpoints
        try:
            await hub.sync(endpoints)
            endpoints.running_endpoints = list
            result = await group_read(gateway, server["slug"], token)
            assert result[0].text != "Member response"
        finally:
            await hub.close()

    try:
        asyncio.run(read_after_retirement())
    finally:
        client.delete("/api/groups/lab")
        client.delete(f"/api/servers/{server['id']}")


@pytest.mark.parametrize("desktop", ["unowned"], indirect=True)
def test_historical_null_owner_token_cannot_open_a_personal_server(client, desktop):
    url = desktop.removesuffix("/account-setup")
    unowned = client.get(url).raise_for_status().json()
    historical = mint(client, {}, unowned["id"])
    try:
        admin, member, uid = _setup(client, local_runners=True)
        client.patch(url, headers=admin, json={"owner_id": uid}).raise_for_status()
        client.post(desktop + "/build", headers=member).raise_for_status()
        client.patch(url, headers=admin, json={"owner_id": None}).raise_for_status()
        read = client.post(f"/s/{unowned['slug']}/mcp", headers=_bearer(historical), json={})
        assert read.status_code == 403
    finally:
        _reset()


@pytest.mark.parametrize("desktop", ["unowned"], indirect=True)
def test_unowned_setup_requires_assignment_before_provisioning(client, desktop):
    for action in ("build", "login", "start", "viewer"):
        response = client.post(f"{desktop}/{action}")
        assert response.status_code == 409
        assert "named owner" in response.json()["detail"]
    server = client.get(desktop.removesuffix("/account-setup")).raise_for_status().json()
    assert server["env"] == {} and not server["enabled"]


@pytest.mark.parametrize("desktop", ["unowned"], indirect=True)
def test_unowned_setup_offers_assignment_instead_of_login_commands(client, desktop):
    info = client.get(desktop).raise_for_status().json()
    assert info["state"] == "owner-required"
    assert "named owner" in info["remedy"]
    assert "commands" not in info and "terminal" not in info
