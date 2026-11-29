"""Exercise wake and recheck through the real control routes and reconciler."""

import asyncio
import json
import shlex
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.supervisor import ports
from conftest import LOOPBACK, mint_token


@pytest.fixture
def idle_server(monkeypatch, tmp_path):
    # Replace the bridge's OS and HTTP boundaries so this also runs without TCP
    # listeners. The actual supervisor, shell setup, readiness client and route run.
    monkeypatch.setattr(get_settings(), "health_interval_s", 0.05)
    monkeypatch.setattr(ports, "listen", lambda host, port: SimpleNamespace(
        getsockname=lambda: (host, port), fileno=lambda: -1, close=lambda: None,
    ))
    spawn = asyncio.create_subprocess_exec

    async def spawn_with_fixture(*argv, **options):
        if argv[1:4] == ("-u", "-m", "app.bridge.host"):
            return await spawn("/bin/sleep", "120", stdout=options["stdout"],
                               start_new_session=options["start_new_session"])
        return await spawn(*argv, **options)

    async def reply(request, http):
        message = json.loads(await request.aread())
        result = {"resultType": "complete", "ttlMs": 0, "cacheScope": "public"}
        if message["method"] == "server/discover":
            result.update(supportedVersions=["2026-07-28"], capabilities={"tools": {}})
        elif message["method"] == "tools/list":
            result["tools"] = [{"name": "fixture", "inputSchema": {"type": "object"}}]
        else:
            pytest.fail(f"Unexpected bridge request: {message['method']}")
        body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result})
        return http.Response(200, headers={"content-type": "application/json"},
                             stream=http.ByteStream(body.encode()))

    probing = Event()
    release = Event()

    async def serve_diagnosis(_transport, request):
        if not probing.is_set():
            probing.set()
            assert await asyncio.to_thread(release.wait, 5), "test did not release diagnosis"
        return await reply(request, httpx)

    async def serve_readiness(_transport, request):
        return await reply(request, httpx2)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn_with_fixture)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", serve_diagnosis)
    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", serve_readiness)
    setup_runs = tmp_path / "setup-runs"
    fail_next = shlex.quote(str(tmp_path / "fail-next"))
    with TestClient(app, headers=LOOPBACK) as client:
        client.headers["authorization"] = f"Bearer {mint_token('control')}"
        assert client.patch("/api/settings", json={"control_plane_auth": "always"}).is_success
        response = client.post("/api/servers", json={
            "name": "Wake fixture", "runner": "command", "command": "echo", "enabled": True,
            "setup_script": (
                f"printf x >> {shlex.quote(str(setup_runs))}\n"
                f"if test -f {fail_next}; then rm {fail_next}; exit 1; fi"
            ),
            "auth_provider": "none", "idle_timeout_s": 1, "start_timeout_s": 5,
        })
        assert response.status_code == 201, response.text
        path = f"/api/servers/{response.json()['id']}"
        try:
            deadline = monotonic() + 12
            while (state := client.get(path).json()["state"]) != "idle":
                assert state != "failed" and monotonic() < deadline, client.get(path).text
                sleep(0.05)
            assert setup_runs.read_text() == "x"
            yield client, path, setup_runs, probing, release
        finally:
            release.set()
            client.post(path + "/disable")
            client.delete(path)
            client.patch("/api/settings", json={"control_plane_auth": "auto"})


def test_wake_rechecks_direct_discovery_after_readiness(idle_server):
    client, path, setup_runs, _, release = idle_server
    release.set()
    response = client.post(path + "/diagnostics/wake")
    assert response.status_code == 200, response.text
    discovery = next(stage for stage in response.json()["stages"] if stage["stage"] == "discovery")
    assert (discovery["status"], discovery["evidence"], setup_runs.read_text()) == (
        "pass", "1 tool on the first page.", "xx",
    )



def test_duplicate_wake_cannot_activate_again_while_recheck_is_in_flight(idle_server):
    client, path, setup_runs, probing, release = idle_server
    wake = path + "/diagnostics/wake"
    with ThreadPoolExecutor(max_workers=1) as callers:
        first = callers.submit(client.post, wake)
        try:
            assert probing.wait(3), "the first wake did not reach diagnosis"
            # Let the full idle window pass during discovery.
            sleep(1.2)
            duplicate = client.post(wake)
            assert duplicate.status_code == 409, duplicate.text
            assert setup_runs.read_text() == "xx"
        finally:
            release.set()
        assert first.result(timeout=3).json()["stages"][-1]["reason"] == "tools_listed"


def test_passive_check_offers_wake_and_leaves_server_idle(idle_server):
    client, path, setup_runs, _, _ = idle_server
    report = client.post(path + "/diagnostics").json()
    assert report["can_wake"] is True
    activation = next(stage for stage in report["stages"] if stage["stage"] == "activation")
    assert (activation["reason"], client.get(path).json()["state"], setup_runs.read_text()) == (
        "server_idle", "idle", "x",
    )


def test_wake_requires_control_access_to_the_server(idle_server):
    client, path, setup_runs, _, _ = idle_server
    member = client.post("/api/users", json={"name": "Another operator", "role": "member"})
    assert member.status_code == 201, member.text
    user_path = f"/api/users/{member.json()['id']}"
    try:
        login = client.post(user_path + "/credentials").json()["token"]
        data = client.post("/api/tokens", json={"name": "Direct only", "scope": path.split("/")[-1]})
        assert data.status_code == 201, data.text
        token = data.json()
        try:
            wake = path + "/diagnostics/wake"
            foreign = client.post(wake, headers={"authorization": f"Bearer {login}"})
            assert (foreign.status_code, foreign.json()["detail"]) == (404, "server not found")
            scoped = client.post(wake, headers={"authorization": f"Bearer {token['token']}"})
            assert scoped.status_code == 403
            assert (client.get(path).json()["state"], setup_runs.read_text()) == ("idle", "x")
        finally:
            client.delete(f"/api/tokens/{token['id']}")
    finally:
        client.delete(user_path)



def test_wake_rechecks_after_a_supervised_startup_retry(idle_server):
    client, path, setup_runs, _, release = idle_server
    release.set()
    assert client.patch(path, json={"start_timeout_s": 1}).json()["state"] == "idle"
    setup_runs.with_name("fail-next").touch()
    report = client.post(path + "/diagnostics/wake").json()
    assert (report["stages"][-1]["reason"], setup_runs.read_text()) == ("tools_listed", "xxx")


def test_idle_group_check_stays_passive_without_offering_direct_wake(idle_server):
    client, path, setup_runs, _, _ = idle_server
    sid = path.rsplit("/", 1)[1]
    assert client.put("/api/groups/team", json={"members": [sid]}).is_success
    try:
        report = client.post(path + "/diagnostics?group=team").json()
        assert (report["route"], report["can_wake"]) == ("/g/team/mcp", False)
        assert (client.get(path).json()["state"], setup_runs.read_text()) == ("idle", "x")
    finally:
        client.delete("/api/groups/team")


def test_wake_refuses_a_group_target_before_activation(idle_server):
    client, path, setup_runs, _, release = idle_server
    release.set()
    response = client.post(path + "/diagnostics/wake?group=team")
    assert response.status_code == 422
    assert (client.get(path).json()["state"], setup_runs.read_text()) == ("idle", "x")
