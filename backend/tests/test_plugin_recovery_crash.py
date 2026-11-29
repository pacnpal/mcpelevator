"""Kill the gateway after durable v2 preview and recover through fresh processes."""

import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from test_blueprints import approve as approve_package
from test_blueprints import install
from test_contributed_tool_policy import initialize, rpc
from test_detached_blueprints import launch_worker
from test_publication_upgrade import enable_v2, publish
from test_runbook_publication import API, approve, mounted, preview

__all__ = ["install", "mounted"]


BACKEND = Path(__file__).resolve().parents[1]
ADMIN = {"Authorization": "Bearer fixture-admin"}


@contextmanager
def boot(data, *, recovery=False):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("MCPE_")
        }
        env.update(
            MCPE_PORT=str(port),
            MCPE_DATA_DIR=str(data),
            MCPE_ADMIN_TOKEN="fixture-admin",
            MCPE_CATALOG_MIRROR="false",
            MCPE_CONTROL_MCP=str(recovery),
            MCPE_PLUGIN_RECOVERY=str(recovery),
        )
        fd = listener.fileno()
        with (data / "gateway.log").open("a") as log:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--fd",
                    str(fd),
                    "--no-access-log",
                ],
                cwd=BACKEND,
                env=env,
                pass_fds=[fd],
                stdout=log,
                stderr=log,
            )
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}", headers=ADMIN, timeout=20
            ) as api:
                deadline = time.monotonic() + 30
                while True:
                    assert proc.poll() is None and time.monotonic() < deadline, (
                        data / "gateway.log"
                    ).read_text()
                    try:
                        if api.get("/api/health", timeout=1).is_success:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.05)
                yield api, proc
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=30)


def wait_running(api, sid):
    deadline = time.monotonic() + 45
    while True:
        row = api.get(f"/api/servers/{sid}").raise_for_status().json()
        if row["state"] == "running":
            return row
        assert row["state"] != "failed" and time.monotonic() < deadline, row[
            "last_error"
        ]
        time.sleep(0.1)


def test_detached_and_builtin_calls_survive_interrupted_upgrade(
    tmp_path, mounted, install
):
    detached = install(
        namespace="org.detached",
        grants=["server.plan"],
        worker=launch_worker(
            "command",
            sys.executable,
            [str(BACKEND / "tests/health_stdio_fixture.py")],
        ),
    )
    with boot(tmp_path) as (api, proc):
        approve(api)
        first = publish(api)
        approve_package(api, "org.detached/handbook").raise_for_status()
        endpoint = "/api/blueprints/org.detached/studio"
        plan = (
            api.post(endpoint + "/preview", json={"input": {"title": "Independent"}})
            .raise_for_status()
            .json()
        )
        sibling = (
            api.post(endpoint + "/commit", json={"preview_id": plan["preview_id"]})
            .raise_for_status()
            .json()
        )
        enable_v2(api, mounted)
        staged = preview(api, edit={**first, "upgrade": True}).raise_for_status().json()
        # Interrupt between durable preview and commit. Both saved Servers are stopped.
        proc.kill()
        proc.wait(timeout=5)

    detached.unlink()
    with boot(tmp_path, recovery=True) as (api, _):
        (receipt,) = (
            api.get("/api/settings/plugins/recovery")
            .raise_for_status()
            .json()["staged_upgrades"]
        )
        assert receipt["preview_id"] == staged["preview_id"]
        assert (
            api.get(API + "/servers/" + first["server_id"]).json()["binding_revision"]
            == first["revision"]
        )
        api.post(f"/api/servers/{sibling['id']}/enable").raise_for_status()
        independent = wait_running(api, sibling["id"])
        (builtin,) = [
            s for s in api.get("/api/servers").json() if s["runner"] == "mcpelevator"
        ]
        wait_running(api, builtin["id"])
        direct = f"/s/{independent['slug']}/mcp"
        sid = initialize(api, direct)
        reply, _ = rpc(
            api, direct, "tools/call", {"name": "ping", "arguments": {}}, sid
        )
        assert reply["result"]["content"][0]["text"] == "pong"
        control = "/s/mcpelevator/mcp"
        sid = initialize(api, control)
        tools, _ = rpc(api, control, "tools/list", {}, sid)
        assert "list_servers" in {tool["name"] for tool in tools["result"]["tools"]}


def test_recovery_keeps_usage_local_with_an_export_destination(tmp_path):
    from http.server import BaseHTTPRequestHandler
    from threading import Event

    from test_usage_export_socket import _server

    received = Event()

    class Observer(BaseHTTPRequestHandler):
        def do_POST(self):
            received.set()
            self.send_response(204)
            self.end_headers()

    observer, thread = _server(Observer)
    try:
        with boot(tmp_path, recovery=True) as (api, _):
            api.put(
                "/api/usage/export",
                json={"url": f"http://127.0.0.1:{observer.server_port}/usage"},
            ).raise_for_status()
            row = (
                api.post(
                    "/api/servers",
                    json={
                        "name": "Local usage",
                        "runner": "command",
                        "command": sys.executable,
                        "args": [str(BACKEND / "tests/health_stdio_fixture.py")],
                        "enabled": True,
                    },
                )
                .raise_for_status()
                .json()
            )
            wait_running(api, row["id"])
            direct = f"/s/{row['slug']}/mcp"
            result, _ = rpc(
                api,
                direct,
                "tools/call",
                {"name": "ping", "arguments": {}},
                initialize(api, direct),
            )
            assert result["result"]["content"][0]["text"] == "pong"
            counts = (
                api.get("/api/usage/outcomes", params={"server_id": row["id"]})
                .raise_for_status()
                .json()
            )
            assert sum(item["confirmed"] for item in counts["summary"]) == 1
            assert not received.wait(1), (
                "Recovery delivered usage to the external observer"
            )
    finally:
        observer.shutdown()
        observer.server_close()
        thread.join(timeout=2)
