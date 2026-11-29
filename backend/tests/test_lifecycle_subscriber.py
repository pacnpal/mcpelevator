"""Control REST and external HTTP subscriber behavior through the application lifespan."""

import asyncio
import json
import shlex
import sys
import time
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread

import httpx
import pytest
from conftest import LOOPBACK, create_server
from fastapi.testclient import TestClient

from app import db
from app.config import get_settings
from app.main import create_app

SUBSCRIBER = "/api/lifecycle-subscriber"


@pytest.fixture
def receiver(monkeypatch):
    received = Queue()

    async def reply(request):
        return 503

    def respond_with(handler):
        nonlocal reply
        reply = handler

    transport = httpx.AsyncHTTPTransport.handle_async_request

    async def handle(self, request):
        if request.url.host != "subscriber.invalid":
            return await transport(self, request)
        received.put(json.loads(request.content))
        return httpx.Response(await reply(request))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    return received, respond_with


@pytest.fixture
def lifecycle_env(monkeypatch, tmp_path):
    # Fresh installation per case. A second lifespan in a case keeps the same data directory.
    with monkeypatch.context() as env:
        env.setenv("MCPE_DATA_DIR", str(tmp_path))
        env.setattr(db, "_engine", None)
        get_settings.cache_clear()
        try:
            yield env
        finally:
            get_settings.cache_clear()


@pytest.fixture
def subscriber_app(lifecycle_env, receiver):
    lifecycle_env.setenv("MCPE_LIFECYCLE_SUBSCRIBER_URL", "http://subscriber.invalid/events")
    lifecycle_env.setenv("MCPE_LIFECYCLE_SUBSCRIBER_TOKEN", "fixture-subscriber-token")
    lifecycle_env.setenv("MCPE_MAX_RUNNING", "0")
    return create_app()


def _until(read, condition, timeout=6):
    deadline = time.monotonic() + timeout
    while True:
        value = read()
        if condition(value):
            return value
        assert time.monotonic() < deadline, value
        time.sleep(0.02)


def _fail_activation(client, name="at-capacity"):
    server = create_server(client, name=name)
    path = f"/api/servers/{server['id']}"
    assert client.post(f"{path}/enable").status_code == 200
    _until(lambda: client.get(path).json(), lambda body: body["state"] == "failed")
    return server["id"]


def test_failed_activation_adds_one_pending_event(subscriber_app):
    with TestClient(subscriber_app, headers=LOOPBACK) as client:
        _fail_activation(client)
        status = client.get(SUBSCRIBER)
        assert status.status_code == 200, status.text
        assert (status.json()["cursor"], status.json()["pending"]) == (0, 1)


def test_subscriber_acknowledges_one_committed_transition(subscriber_app, receiver):
    received, respond_with = receiver

    with TestClient(subscriber_app, headers=LOOPBACK) as client:
        async def accept(request):
            response = await asyncio.to_thread(client.get, SUBSCRIBER)
            assert response.json()["pending"] == 1
            return 204

        respond_with(accept)
        server_id = _fail_activation(client)
        event = received.get(timeout=6)
        assert event.pop("id")
        assert event.pop("occurred_at").endswith("Z")
        assert event == {
            "cursor": 1, "server_id": server_id, "previous_state": "stopped", "state": "failed",
        }
        status = _until(
            lambda: client.get(SUBSCRIBER).json(),
            lambda body: body["cursor"] == 1,
        )
        assert status["pending"] == 0


def test_retry_budget_pauses_without_advancing_the_cursor(subscriber_app, receiver):
    received, respond_with = receiver
    with TestClient(subscriber_app, headers=LOOPBACK) as client:
        server_id = _fail_activation(client)
        event = received.get(timeout=6)
        assert event["server_id"] == server_id
        assert received.get(timeout=6) == event
        assert received.get(timeout=6) == event
        status = _until(
            lambda: client.get(SUBSCRIBER).json(), lambda body: body.get("paused"),
        )
        assert (status["cursor"], status["pending"], status["failed_attempts"]) == (0, 1, 3)
        assert status["last_failure"] == "http_503"
        assert status["lag_seconds"] > 0
        with pytest.raises(Empty):
            received.get(timeout=1)

    async def accept(request):
        return 204

    respond_with(accept)
    with TestClient(create_app(), headers=LOOPBACK) as client:
        assert client.get(SUBSCRIBER).json()["paused"]
        assert client.post(f"{SUBSCRIBER}/replay", json={}).status_code == 202
        assert received.get(timeout=6) == event
        status = _until(
            lambda: client.get(SUBSCRIBER).json(),
            lambda body: body["cursor"] >= 1 and body["pending"] == 0,
        )
        assert (status["paused"], status["failed_attempts"]) == (False, 0)


def test_replay_after_restart_preserves_ids_and_order(subscriber_app, receiver):
    received, respond_with = receiver

    async def accept(request):
        return 204

    respond_with(accept)
    with TestClient(subscriber_app, headers=LOOPBACK) as client:
        server_id = _fail_activation(client)
        assert client.post(f"/api/servers/{server_id}/disable").status_code == 200
        original = [received.get(timeout=6), received.get(timeout=6)]
        assert [(event["cursor"], event["state"]) for event in original] == [
            (1, "failed"), (2, "stopped"),
        ]
        _until(lambda: client.get(SUBSCRIBER).json(), lambda body: body["cursor"] == 2)

    with TestClient(create_app(), headers=LOOPBACK) as client:
        assert client.get(SUBSCRIBER).json()["cursor"] == 2
        replay = client.post(f"{SUBSCRIBER}/replay", json={"after": 0})
        assert replay.status_code == 202, replay.text
        assert [received.get(timeout=6), received.get(timeout=6)] == original


def test_restart_delivers_the_boot_reset_before_reactivation(subscriber_app, receiver):
    received, respond_with = receiver

    async def accept(request):
        return 204

    respond_with(accept)
    with TestClient(subscriber_app, headers=LOOPBACK) as client:
        server_id = _fail_activation(client)
        assert received.get(timeout=6)["state"] == "failed"
        _until(lambda: client.get(SUBSCRIBER).json(), lambda body: body["cursor"] == 1)

    with TestClient(create_app(), headers=LOOPBACK):
        reset = received.get(timeout=6)
        assert (reset["cursor"], reset["server_id"], reset["previous_state"], reset["state"]) == (
            2, server_id, "failed", "stopped",
        )
        reactivated = received.get(timeout=6)
        assert (reactivated["cursor"], reactivated["previous_state"], reactivated["state"]) == (
            3, "stopped", "failed",
        )


def test_replay_takes_precedence_over_an_acknowledgement_in_flight(subscriber_app, receiver):
    received, respond_with = receiver
    release = Event()

    async def delayed_ack(request):
        while not release.is_set():
            await asyncio.sleep(0.02)
        return 204

    respond_with(delayed_ack)
    with TestClient(subscriber_app, headers=LOOPBACK) as client:
        _fail_activation(client)
        event = received.get(timeout=6)
        replay = client.post(f"{SUBSCRIBER}/replay", json={})
        assert replay.status_code == 202, replay.text
        release.set()
        assert received.get(timeout=6) == event


def test_hanging_subscriber_times_out_without_blocking_reconcile(subscriber_app, receiver):
    received, respond_with = receiver

    async def hang(request):
        await asyncio.Event().wait()

    respond_with(hang)
    with TestClient(subscriber_app, headers=LOOPBACK) as client:
        _fail_activation(client)
        received.get(timeout=6)
        _fail_activation(client, name="second-at-capacity")
        status = client.get(SUBSCRIBER).json()
        assert (status["cursor"], status["pending"], status["failed_attempts"]) == (0, 2, 0)
        status = _until(
            lambda: client.get(SUBSCRIBER).json(), lambda body: body["failed_attempts"] == 1,
        )
        assert status["last_failure"] == "timeout"


def test_deleting_a_server_commits_its_final_event(subscriber_app, receiver):
    received, respond_with = receiver

    async def accept(request):
        return 204

    respond_with(accept)
    with TestClient(subscriber_app, headers=LOOPBACK) as client:
        server = create_server(client, name="deleting")
        path = f"/api/servers/{server['id']}"
        assert client.delete(path).status_code == 204
        event = received.get(timeout=6)
        assert (event["server_id"], event["previous_state"], event["state"]) == (
            server["id"], "stopped", "deleted",
        )
        assert client.get(path).status_code == 404


def test_subscriber_credentials_are_sent_in_the_authorization_header(subscriber_app, receiver):
    _, respond_with = receiver
    authorization = Queue()

    async def accept(request):
        authorization.put(request.headers.get("Authorization"))
        return 204

    respond_with(accept)
    with TestClient(subscriber_app, headers=LOOPBACK) as client:
        _fail_activation(client)
        assert authorization.get(timeout=6) == "Bearer fixture-subscriber-token"


def test_only_admin_can_inspect_or_control_delivery(lifecycle_env):
    lifecycle_env.setenv("MCPE_ADMIN_TOKEN", "fixture-admin-token")
    admin = {"Authorization": "Bearer fixture-admin-token"}
    with TestClient(create_app(), headers=LOOPBACK) as client:
        assert client.patch(
            "/api/settings", headers=admin, json={"control_plane_auth": "always"},
        ).status_code == 200
        assert client.get(SUBSCRIBER).status_code == 401
        assert client.post(f"{SUBSCRIBER}/replay", json={}).status_code == 401

        user = client.post("/api/users", headers=admin, json={"name": "member", "role": "member"})
        assert user.status_code == 201, user.text
        issued = client.post(f"/api/users/{user.json()['id']}/credentials", headers=admin)
        assert issued.status_code == 201, issued.text
        member = {"Authorization": f"Bearer {issued.json()['token']}"}
        assert client.get(SUBSCRIBER, headers=member).status_code == 403
        assert client.post(f"{SUBSCRIBER}/replay", headers=member, json={}).status_code == 403

        assert not client.get(SUBSCRIBER, headers=admin).json()["configured"]
        assert client.post(f"{SUBSCRIBER}/replay", headers=admin, json={}).status_code == 409


def test_real_activation_reaches_running_while_subscriber_hangs(lifecycle_env, tmp_path):
    received = Queue()
    release = Event()
    allow_setup = tmp_path / "allow-setup"

    class Subscriber(BaseHTTPRequestHandler):
        def do_POST(self):
            received.put(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            if release.wait(15):
                with suppress(BrokenPipeError, ConnectionResetError):
                    self.send_response(204)
                    self.end_headers()

    try:
        subscriber = ThreadingHTTPServer(("127.0.0.1", 0), Subscriber)
    except PermissionError as exc:
        pytest.skip(f"loopback bind prohibited: {exc}")
    lifecycle_env.setenv(
        "MCPE_LIFECYCLE_SUBSCRIBER_URL", f"http://127.0.0.1:{subscriber.server_port}/events",
    )
    lifecycle_env.setenv("MCPE_MAX_RUNNING", "1")
    thread = Thread(target=subscriber.serve_forever, daemon=True)
    thread.start()
    try:
        with TestClient(create_app(), headers=LOOPBACK) as client:
            created = client.post("/api/servers", json={
                "name": "ready-during-delivery",
                "runner": "command",
                "command": sys.executable,
                "args": [str(Path(__file__).with_name("health_stdio_fixture.py"))],
                "setup_script": f"while [ ! -e {shlex.quote(str(allow_setup))} ]; do sleep 0.05; done",
            })
            assert created.status_code == 201, created.text
            server = created.json()
            assert client.post(f"/api/servers/{server['id']}/enable").status_code == 200
            first = received.get(timeout=6)
            assert (first["server_id"], first["state"]) == (server["id"], "starting")
            allow_setup.touch()
            _until(
                lambda: client.get(f"/api/health/{server['slug']}").status_code,
                lambda status: status == 200,
            )
            status = client.get(SUBSCRIBER).json()
            assert (status["cursor"], status["failed_attempts"]) == (0, 0)
            release.set()
            running = received.get(timeout=6)
            assert (running["cursor"], running["state"]) == (2, "running")
    finally:
        release.set()
        subscriber.shutdown()
        subscriber.server_close()
        thread.join()
