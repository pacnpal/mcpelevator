"""Desktop setup through the owner-facing control API, using synthetic accounts."""

import asyncio
import shlex
import sys

import pytest
from app.main import app
from conftest import LOOPBACK, create_server
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    with TestClient(app, headers=LOOPBACK) as client:
        yield client


def test_unmanaged_server_offers_manual_handoff(client):
    server = create_server(client, name="Private terminal")
    result = client.get(f"/api/servers/{server['id']}/account-setup")
    assert result.status_code == 200
    assert result.json()["state"] == "manual"
    assert "serving OS account" in result.json()["remedy"]


def provider_manifest(ref, url):
    return {
        "point": "server.setup@1",
        "namespace": "desktop",
        "name": "lists",
        "version": "1.0.0",
        "runner": "command",
        "repo_url": url,
        "repo_ref": ref,
        "build": "cp peer.cjs cli.cjs",
        "runtime": [sys.executable, "lists_peer.py"],
        "login": ["node", "cli.cjs", "login-browser"],
        "verify": ["node", "cli.cjs", "status", "--validate"],
        "logout": ["node", "cli.cjs", "logout"],
        "profile_env": "LISTS_PROFILE",
        "storage": "system-vault",
        "login_method": "browser",
    }


@pytest.fixture
def mounted_provider():
    import json

    from app.config import get_settings

    path = get_settings().data_dir / "plugins" / "desktop" / "lists.json"
    path.parent.mkdir(parents=True, exist_ok=True)

    def mount(doc):
        path.write_text(json.dumps(doc))

    yield mount
    path.unlink(missing_ok=True)


def test_operator_can_review_setup_execution_grant(client, mounted_provider):
    mounted_provider(provider_manifest("1" * 40, "https://fixture.invalid/lists"))
    inventory = client.get("/api/settings/plugins").json()
    assert [
        (p["name"], p["grants"], p["enabled"])
        for p in inventory
        if p["namespace"] == "desktop"
    ] == [("lists", ["setup.execute"], False)]


@pytest.fixture
def named_operator(client):
    from test_ownership import _bearer, _reset

    user = (
        client.post("/api/users", json={"name": "Setup operator", "role": "admin"})
        .raise_for_status()
        .json()
    )
    token = (
        client.post(f"/api/users/{user['id']}/credentials")
        .raise_for_status()
        .json()["token"]
    )
    client.headers.update(_bearer(token))
    client.patch(
        "/api/settings", json={"control_plane_auth": "always"}
    ).raise_for_status()
    try:
        yield
    finally:
        _reset()


@pytest.fixture
def desktop(client, mounted_provider, tmp_path, monkeypatch, request):
    """A local Git remote and signed-off provider. No network or real account."""
    import subprocess
    from pathlib import Path

    if getattr(request, "param", "") != "unowned":
        request.getfixturevalue("named_operator")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    peer = Path(__file__).with_name("account_setup_fixtures") / "desktop.cjs"
    (tmp_path / "peer.cjs").write_bytes(peer.read_bytes())
    (tmp_path / "lists_peer.py").write_bytes(
        peer.with_name("lists_peer.py").read_bytes()
    )
    memory = getattr(request, "param", "") == "memory"
    if memory:
        (tmp_path / "memory.py").write_bytes(
            peer.with_name("memory_peer.py").read_bytes()
        )
    git("add", ".")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "Synthetic desktop",
    )
    url = "https://fixture.invalid/lists"
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{tmp_path.as_uri()}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", url)
    doc = provider_manifest(git("rev-parse", "HEAD"), url)
    if getattr(request, "param", "") == "pausable-build":
        doc["build"] = "node peer.cjs build && " + doc["build"]
    if getattr(request, "param", "") == "single-build":
        doc["build"] = "mkdir build-once && " + doc["build"]
    if getattr(request, "param", "") == "failed-build":
        doc["build"] += " && false"
    if memory:
        import sys

        doc.update(
            name="lists",
            storage="memory",
            login_method="device-code",
            runtime=[sys.executable, "memory.py"],
        )
    mounted_provider(doc)
    pin = next(
        p
        for p in client.get("/api/settings/plugins").json()
        if p["namespace"] == "desktop"
    )
    approved = client.put(
        "/api/settings/plugins/desktop/lists/approval",
        json={k: pin[k] for k in ("digest", "grants")},
    )
    assert approved.status_code == 204, approved.text
    launch = {
        "runner": "command",
        "command": doc["runtime"][0],
        "args": doc["runtime"][1:],
        "repo_url": url,
        "repo_ref": doc["repo_ref"],
        "post_clone_script": doc["build"],
    }
    if getattr(request, "param", "") == "detached":
        response = client.post("/api/servers/import-definition", json={
            "version": 1,
            "name": "Owner lists",
            "launch": {**launch, "required_env": ["LISTS_PROFILE", "LISTS_API_TOKEN"]},
        })
    else:
        response = client.post("/api/servers", json={"name": "Owner lists", **launch})
    response.raise_for_status()
    return f"/api/servers/{response.json()['id']}/account-setup"


def test_unapproved_provider_cannot_launch_login(client, mounted_provider, named_operator):
    doc = provider_manifest("1" * 40, "https://fixture.invalid/lists")
    mounted_provider(doc)
    server = client.post(
        "/api/servers",
        json={
            "name": "No grant",
            "runner": "command",
            "command": doc["runtime"][0],
            "args": doc["runtime"][1:],
            "repo_url": doc["repo_url"],
            "repo_ref": doc["repo_ref"],
            "post_clone_script": doc["build"],
        },
    ).json()
    result = client.post(f"/api/servers/{server['id']}/account-setup/login")
    assert result.status_code == 403


def test_owner_builds_pinned_runtime_before_serving(client, desktop):
    result = client.post(desktop + "/build")
    assert result.status_code == 200, result.text
    assert result.json()["state"] == "built"
    runtime = client.get(desktop.removesuffix("/account-setup")).json()
    assert runtime["enabled"] is False
    assert runtime["env"]["LISTS_PROFILE"].startswith("mcpe-")


@pytest.fixture
def built(client, desktop):
    assert client.post(desktop + "/build").json()["state"] == "built"
    return desktop


def test_login_uses_the_serving_profile(client, built):
    result = client.post(built + "/login")
    assert result.json() == {"state": "signed-in"}
    # Run the saved launch command as a fresh upstream process.
    assert asyncio.run(read_lists(client, built)).data == ["Fixture owner list"]


async def read_lists(client, endpoint):
    from app.config import get_settings
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    server = client.get(endpoint.removesuffix("/account-setup")).json()
    async with Client(
        StdioTransport(
            command=server["command"],
            args=server["args"],
            cwd=get_settings().data_dir / "repos" / server["id"],
            env=server["env"],
        )
    ) as peer:
        return await peer.call_tool("lists", {}, raise_on_error=False)


def test_second_action_cannot_overlap_same_profile_login(
    client, built, tmp_path, monkeypatch
):
    import time
    from concurrent.futures import ThreadPoolExecutor

    marker = tmp_path / "login-open"
    monkeypatch.setenv("FIXTURE_LOGIN_MARKER", str(marker))
    with ThreadPoolExecutor() as pool:
        first = pool.submit(client.post, built + "/login")
        for _ in range(200):
            if marker.exists():
                break
            time.sleep(0.025)
        assert marker.exists()
        try:
            assert client.post(built + "/login").status_code == 409
        finally:
            marker.unlink(missing_ok=True)
        assert first.result().status_code == 200


def test_verify_reports_only_validated_account_state(client, built):
    assert client.post(built + "/verify").json().get("state") == "sign-in-required"
    client.post(built + "/login").raise_for_status()
    assert client.post(built + "/verify").json()["state"] == "verified"


def test_start_requires_verification_and_queues_existing_server(client, built):
    assert client.post(built + "/start").status_code == 409
    client.post(built + "/login").raise_for_status()
    assert client.post(built + "/start").json()["state"] == "starting"
    server_url = built.removesuffix("/account-setup")
    try:
        assert client.get(server_url).json()["enabled"] is True
    finally:
        client.post(server_url + "/disable").raise_for_status()


@pytest.mark.parametrize("desktop", ["detached"], indirect=True)
def test_setup_start_requires_the_detached_servers_remaining_bindings(client, built):
    client.post(built + "/login").raise_for_status()
    result = client.post(built + "/start")
    assert (result.status_code, result.json()["detail"]) == (
        400, "Missing bindings: LISTS_API_TOKEN"
    )
    server = client.get(built.removesuffix("/account-setup")).json()
    assert server["enabled"] is False


def test_disconnect_removes_fresh_process_access(client, built):
    client.post(built + "/login").raise_for_status()
    assert asyncio.run(read_lists(client, built)).data == ["Fixture owner list"]
    assert client.post(built + "/disconnect").json().get("state") == "disconnected"
    assert asyncio.run(read_lists(client, built)).is_error
    assert client.post(built + "/verify").json()["state"] == "sign-in-required"


def test_missing_display_offers_serving_desktop(client, built, monkeypatch):
    monkeypatch.setenv("FIXTURE_ERROR", "Missing X server or $DISPLAY")
    assert client.post(built + "/login").json() == {
        "state": "missing-display",
        "remedy": "Use a desktop session on the serving machine or connect an authenticated desktop endpoint.",
    }


def test_missing_browser_identifies_install_remedy(client, built, monkeypatch):
    monkeypatch.setenv("FIXTURE_ERROR", "No supported browser was found.")
    assert client.post(built + "/login").json() == {
        "state": "missing-browser",
        "remedy": "Install a supported Chromium browser on the serving machine.",
    }


def test_verify_locked_vault_identifies_unlock_remedy(client, built, monkeypatch):
    monkeypatch.setenv("FIXTURE_ERROR", "The keyring is locked")
    result = client.post(built + "/verify").raise_for_status().json()
    assert set(result.pop("observation")) == {"observed_at", "machine_ref", "profile_ref"}
    assert result == {
        "state": "vault-unavailable",
        "remedy": "Unlock or enable the OS credential vault for the serving OS account, then retry.",
    }


def test_verify_unavailable_secret_service_identifies_vault_remedy(
    client, built, monkeypatch
):
    monkeypatch.setenv(
        "FIXTURE_ERROR", "Couldn't access platform storage: PermissionDenied"
    )
    result = client.post(built + "/verify").raise_for_status().json()
    assert result["state"] == "vault-unavailable"
    assert result["remedy"] == (
        "Unlock or enable the OS credential vault for the serving OS account, then retry."
    )


def test_rejected_session_and_offline_verification_have_distinct_remedies(
    client, built, monkeypatch
):
    monkeypatch.setenv("FIXTURE_ERROR", "Unable to reach Giftful")
    assert client.post(built + "/verify").json()["state"] == "inconclusive"
    monkeypatch.setenv("FIXTURE_ERROR", "Giftful rejected the saved session.")
    assert client.post(built + "/verify").json()["state"] == "sign-in-required"


def test_setup_describes_machine_profile_and_exact_approved_actions(client, desktop):
    info = client.get(desktop).json()
    assert info["state"] == "ready"
    assert info["machine"] and info["profile"].startswith("mcpe-")
    assert info["commands"] == {
        "build": "cp peer.cjs cli.cjs",
        "login": "node cli.cjs login-browser",
        "verify": "node cli.cjs status --validate",
        "start": shlex.join([sys.executable, "lists_peer.py"]),
        "disconnect": "node cli.cjs logout",
    }


def test_giftful_offers_private_terminal_for_same_vault_profile(client, named_operator):
    from pathlib import Path

    from app.config import get_settings

    manifest = Path(__file__).parents[1] / "sdk/examples/giftful/desktop.json"
    mount = get_settings().data_dir / "plugins/giftful/desktop.json"
    mount.parent.mkdir(parents=True, exist_ok=True)
    mount.write_bytes(manifest.read_bytes())
    try:
        pin = next(
            p
            for p in client.get("/api/settings/plugins").json()
            if p["namespace"] == "giftful"
        )
        client.put(
            "/api/settings/plugins/giftful/desktop/approval",
            json={k: pin[k] for k in ("digest", "grants")},
        ).raise_for_status()
        server = client.post(
            "/api/servers",
            json={
                "name": "Giftful",
                "runner": "command",
                "command": "node",
                "args": ["dist/index.js"],
                "repo_url": "https://github.com/matt-pulsipher/giftful-mcp",
                "repo_ref": "9f689754a308b6050c208efbea4ebfa18432c090",
                "post_clone_script": "npm ci && npm run build",
            },
        ).json()
        info = client.get(f"/api/servers/{server['id']}/account-setup").json()
        assert info["commands"]["login"] == "node dist/cli.js login-browser"
        assert info.get("terminal", "").endswith(
            f"GIFTFUL_PROFILE={info['profile']} GIFTFUL_AUTH_STORAGE=system node dist/cli.js login"
        )
    finally:
        mount.unlink()


@pytest.mark.parametrize("desktop", ["memory"], indirect=True)
def test_memory_provider_hands_login_to_its_serving_process(client, desktop):
    client.post(desktop + "/build").raise_for_status()
    result = client.post(desktop + "/login").json()
    assert result.get("state") == "runtime-login"
    assert "device code" in result["remedy"]
    assert client.post(desktop + "/start").json().get("state") == "starting"
    assert client.post(desktop + "/disconnect").json().get("state") == "disconnected"


def test_only_owner_with_current_runner_permission_can_operate(client, built):
    from test_ownership import _reset, _setup

    server_url = built.removesuffix("/account-setup")
    try:
        admin, member, uid = _setup(client, local_runners=True)
        assert client.post(built + "/login", headers=member).status_code == 404
        client.patch(
            server_url, headers=admin, json={"owner_id": uid}
        ).raise_for_status()
        assert client.post(built + "/login", headers=admin).status_code == 403
        client.post(built + "/build", headers=member).raise_for_status()
        assert (
            client.post(built + "/login", headers=member).json()["state"] == "signed-in"
        )
        client.patch(
            f"/api/users/{uid}", json={"local_runners": False}, headers=admin
        ).raise_for_status()
        assert client.post(built + "/verify", headers=member).status_code == 403
    finally:
        _reset()


@pytest.mark.parametrize("desktop", ["memory"], indirect=True)
@pytest.mark.asyncio
async def test_fresh_device_peer_loses_memory_only_account(client, desktop):
    from app.config import get_settings
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    client.post(desktop + "/build").raise_for_status()
    server = client.get(desktop.removesuffix("/account-setup")).json()

    def peer():
        return Client(
            StdioTransport(
                command=server["command"],
                args=server["args"],
                env=server["env"],
                cwd=get_settings().data_dir / "repos" / server["id"],
            )
        )

    async with peer() as session:
        code = (await session.call_tool("device_code")).data
        await session.call_tool("finish_device_login", {"code": code})
        assert (await session.call_tool("lists")).data == ["Device owner list"]
    async with peer() as fresh:
        assert (await fresh.call_tool("lists", {}, raise_on_error=False)).is_error


@pytest.mark.parametrize("desktop", ["failed-build"], indirect=True)
def test_failed_build_cannot_launch_partially_built_cli(client, desktop):
    assert client.post(desktop + "/build").status_code == 409
    assert client.post(desktop + "/login").status_code == 409


@pytest.mark.parametrize("desktop", ["single-build"], indirect=True)
def test_serving_bridge_reuses_setup_build_and_reads_own_list(client, desktop):
    import socket
    import time

    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 0))
        except PermissionError:
            pytest.skip("Serving bridge needs host loopback")
    server = desktop.removesuffix("/account-setup")
    client.post(desktop + "/build").raise_for_status()
    client.post(desktop + "/login").raise_for_status()
    client.post(desktop + "/start").raise_for_status()
    try:
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            state = client.get(server).json()
            assert not state["last_error"], state["last_error"]
            if state["state"] == "running":
                break
            time.sleep(0.1)
        result = client.post(server + "/tools/lists/call", json={"arguments": {}})
        assert result.status_code == 200, result.text
        assert "Fixture owner list" in result.json()["content"][0]["text"]
        client.post(desktop + "/disconnect").raise_for_status()
        assert asyncio.run(read_lists(client, desktop)).is_error
    finally:
        client.post(server + "/disable").raise_for_status()


@pytest.mark.parametrize("desktop", ["memory"], indirect=True)
def test_memory_provider_shows_what_runs_in_the_serving_process(client, desktop):
    info = client.get(desktop).json()
    assert info.get("remedy") == (
        "Start the Server and complete its device code in the serving process. Restarting requires a new sign-in."
    )
    assert set(info["commands"]) == {"build", "start", "disconnect"}


def test_control_api_declares_setup_outcomes_for_clients(client):
    api = client.get("/openapi.json").json()
    shape = api["paths"]["/api/servers/{server_id}/account-setup/verify"]["post"][
        "responses"
    ]["200"]["content"]["application/json"]["schema"]
    model = api["components"]["schemas"].get(shape.get("$ref", "").split("/")[-1], {})
    states = model.get("properties", {}).get("state", {}).get("enum", [])
    assert {"verified", "sign-in-required", "inconclusive", "vault-unavailable"} <= set(
        states
    )


def test_offline_checkout_cannot_build_a_different_approved_pin(
    client, built, mounted_provider
):
    server = built.removesuffix("/account-setup")
    unknown_ref = "a" * 40
    doc = provider_manifest(unknown_ref, "https://fixture.invalid/lists")
    mounted_provider(doc)
    pin = next(
        p
        for p in client.get("/api/settings/plugins").json()
        if p["namespace"] == "desktop"
    )
    client.put(
        "/api/settings/plugins/desktop/lists/approval",
        json={k: pin[k] for k in ("digest", "grants")},
    ).raise_for_status()
    client.patch(server, json={"repo_ref": unknown_ref}).raise_for_status()
    assert client.post(built + "/build").status_code == 409
    assert client.post(built + "/login").status_code == 409


def test_changed_approved_build_requires_rebuild_before_login(
    client, built, mounted_provider
):
    server_url = built.removesuffix("/account-setup")
    server = client.get(server_url).json()
    doc = provider_manifest(server["repo_ref"], server["repo_url"])
    doc["build"] += " && node --version"
    mounted_provider(doc)
    pin = next(
        p
        for p in client.get("/api/settings/plugins").json()
        if p["namespace"] == "desktop"
    )
    client.put(
        "/api/settings/plugins/desktop/lists/approval",
        json={k: pin[k] for k in ("digest", "grants")},
    ).raise_for_status()
    client.patch(
        server_url, json={"post_clone_script": doc["build"]}
    ).raise_for_status()
    assert client.post(built + "/login").status_code == 409


def test_reenabled_server_waits_for_logout_before_restart(client, built, tmp_path, monkeypatch):
    import time
    from concurrent.futures import ThreadPoolExecutor, TimeoutError

    server = built.removesuffix("/account-setup")
    client.post(built + "/login").raise_for_status()
    logout_open = tmp_path / "logout-open"
    monkeypatch.setenv("FIXTURE_LOGOUT_MARKER", str(logout_open))
    with ThreadPoolExecutor() as pool:
        disconnect = pool.submit(client.post, built + "/disconnect")
        try:
            deadline = time.monotonic() + 5
            while not logout_open.exists():
                assert time.monotonic() < deadline, "logout did not start"
                time.sleep(0.01)
            client.post(server + "/enable").raise_for_status()
            restart = pool.submit(client.post, server + "/restart")
            with pytest.raises(TimeoutError):
                restart.result(timeout=0.5)
            logout_open.unlink()
            assert disconnect.result().json()["state"] == "disconnected"
            restart.result().raise_for_status()
            assert client.post(built + "/verify").json()["state"] == "sign-in-required"
        finally:
            logout_open.unlink(missing_ok=True)
            client.post(server + "/disable").raise_for_status()


def test_verify_uses_sealed_serving_profile(client, built):
    server = built.removesuffix("/account-setup")
    client.post(built + "/login").raise_for_status()
    client.patch(server, json={"secret_env": ["LISTS_PROFILE"]}).raise_for_status()
    assert client.get(server).json()["env"]["LISTS_PROFILE"] == "<hidden>"
    assert client.post(built + "/verify").json()["state"] == "verified"


@pytest.mark.parametrize("desktop", ["pausable-build"], indirect=True)
def test_enable_during_setup_build_waits_before_restart(client, desktop, tmp_path, monkeypatch):
    import time
    from concurrent.futures import ThreadPoolExecutor, TimeoutError

    server = desktop.removesuffix("/account-setup")
    marker = tmp_path / "build-open"
    monkeypatch.setenv("FIXTURE_BUILD_MARKER", str(marker))
    with ThreadPoolExecutor() as pool:
        build = pool.submit(client.post, desktop + "/build")
        try:
            deadline = time.monotonic() + 5
            while not marker.exists():
                assert time.monotonic() < deadline, "post-clone build did not start"
                time.sleep(0.01)
            client.post(server + "/enable").raise_for_status()
            restart = pool.submit(client.post, server + "/restart")
            with pytest.raises(TimeoutError):
                restart.result(timeout=0.5)
            marker.unlink()
            assert build.result().json()["state"] == "built"
            restart.result().raise_for_status()
            assert client.post(desktop + "/verify").json()["state"] == "sign-in-required"
        finally:
            marker.unlink(missing_ok=True)
            client.post(server + "/disable").raise_for_status()


@pytest.mark.parametrize("desktop", ["pausable-build"], indirect=True)
def test_held_build_allows_another_server_to_restart_and_reconcile(client, desktop, tmp_path, monkeypatch):
    import socket
    import time
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path

    from app.config import get_settings

    # On socket-restricted hosts, port allocation is the last observable step.
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 0))
            loopback = True
        except PermissionError:
            loopback = False
    monkeypatch.setattr(get_settings(), "restart_budget", 1)

    def wait_for_activation(url):
        deadline = time.monotonic() + 30
        while True:
            state = client.get(url).raise_for_status().json()
            if state["state"] in {"running", "failed"}:
                break
            assert time.monotonic() < deadline, state
            time.sleep(0.05)
        if loopback:
            assert state["state"] == "running", state["last_error"]
        else:
            assert state["state"] == "failed"
            assert "no free port" in state["last_error"]

    peer = Path(__file__).with_name("account_setup_fixtures") / "memory_peer.py"
    other = client.post(
        "/api/servers",
        json={
            "name": "Independent setup",
            "runner": "command",
            "command": sys.executable,
            "args": [str(peer.resolve())],
        },
    ).raise_for_status().json()
    other_url = f"/api/servers/{other['id']}"
    marker = tmp_path / "build-open"
    monkeypatch.setenv("FIXTURE_BUILD_MARKER", str(marker))
    target = desktop.removesuffix("/account-setup")
    with ThreadPoolExecutor() as pool:
        build = pool.submit(client.post, desktop + "/build")
        try:
            deadline = time.monotonic() + 5
            while not marker.exists():
                assert time.monotonic() < deadline, "post-clone build did not start"
                time.sleep(0.01)
            client.post(target + "/enable").raise_for_status()
            client.post(other_url + "/enable").raise_for_status()
            restart = pool.submit(client.post, other_url + "/restart")
            restart.result(timeout=3).raise_for_status()
            wait_for_activation(other_url)
            if loopback:
                result = client.post(other_url + "/tools/device_code/call", json={"arguments": {}})
                assert result.raise_for_status().json()["content"][0]["text"] == "TEST-3456"

            target_state = client.get(target).raise_for_status().json()
            assert target_state["state"] == "starting"
            assert target_state["startup_status"]["phase"] == "queued"
            assert not build.done()
            marker.unlink()
            assert build.result(timeout=5).raise_for_status().json()["state"] == "built"
            wait_for_activation(target)
        finally:
            marker.unlink(missing_ok=True)
            client.post(target + "/disable").raise_for_status()
            client.post(other_url + "/disable").raise_for_status()
