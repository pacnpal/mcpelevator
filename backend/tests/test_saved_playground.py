"""Saved cases through the control API and the MCP HTTP wire boundary."""

import asyncio
from contextlib import contextmanager
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx2
import pytest
from fastapi.testclient import TestClient
from fastmcp.client.transports import http as mcp_http

from app.main import create_app
from app.supervisor.supervisor import Supervisor
from conftest import LOOPBACK


@contextmanager
def gateway(server=None):
    app = create_app()
    app.state.supervisor = Supervisor()
    client = TestClient(app, headers=LOOPBACK)
    if server is not None:
        detail = client.get(f"/api/servers/{server['id']}").json()
        # Supply the address of the synthetic bridge at the process boundary.
        app.state.supervisor.units[server["id"]] = SimpleNamespace(
            state="running", host="127.0.0.1", port=49999, slug=server["slug"],
            config_hash=detail["config_hash"], tools=[], startup_status=None,
            pid=None, last_error=None,
        )
    try:
        yield client
    finally:
        client.close()


def mcp_bridge(monkeypatch, respond, *, tools=None):
    async def handle(request):
        request_body = json.loads(request.content)
        method = request_body["method"]
        if method.startswith("notifications/"):
            return httpx2.Response(202)
        if method == "server/discover":
            return httpx2.Response(200, json={
                "jsonrpc": "2.0", "id": request_body["id"],
                "error": {"code": -32601, "message": "Method not found"},
            })
        if method == "initialize":
            result = {
                "protocolVersion": "2025-11-25",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fixture", "version": "1"},
            }
        elif method == "tools/list":
            result = {"tools": tools if tools is not None else [
                {"name": "exact_name", "inputSchema": {"type": "object"}}
            ]}
        else:
            result = await respond(request_body["params"])
            if isinstance(result, httpx2.Response):
                return result
        reply = {"error": result["error"]} if "error" in result else {"result": result}
        return httpx2.Response(200, json={"jsonrpc": "2.0", "id": request_body["id"], **reply})

    monkeypatch.setattr(
        mcp_http, "create_mcp_http_client",
        lambda **kwargs: httpx2.AsyncClient(transport=httpx2.MockTransport(handle), **kwargs),
    )


def create_case_target(client):
    response = client.post("/api/servers", json={
        "name": f"Fixture {uuid4()}", "runner": "remote",
        "command": "http://127.0.0.1:49998/mcp", "auth_provider": "none", "enabled": True,
    })
    assert response.status_code == 201, response.text
    server = response.json()
    return server, f"/api/servers/{server['id']}/playground/cases/{uuid4()}"


def save_sample(client, path, **changes):
    saved = client.put(path, json={
        "label": "Echo synthetic sample", "tool_name": "exact_name",
        "arguments": {"sample": "fixture-only"},
        "assertions": [{"pointer": "/structuredContent/sample", "equals": "fixture-only"}],
        **changes,
    })
    assert saved.status_code == 200, saved.text
    return saved.json()


def test_owner_can_save_synthetic_inputs_and_run_after_restart(monkeypatch):
    async def echo(params):
        assert params["name"] == "exact_name"
        return {"content": [], "structuredContent": {"sample": params["arguments"]["sample"]}}

    mcp_bridge(monkeypatch, echo)
    with gateway() as client:
        server, path = create_case_target(client)
    with gateway(server) as client:
        save_sample(client, path)
    with gateway(server) as client:
        run = client.post(f"{path}/run")
        assert run.status_code == 200, run.text
        assert run.json()["status"] == "passed"


def test_saved_name_survives_rename_and_requires_the_original_alias(monkeypatch):
    async def echo(params):
        assert params["name"] == "exact_name"
        return {"content": [], "structuredContent": {"sample": "fixture-only"}}

    mcp_bridge(monkeypatch, echo)
    with gateway() as client:
        server, path = create_case_target(client)

    with gateway(server) as client:
        save_sample(client, path)
        response = client.patch(f"/api/servers/{server['id']}", json={
            "tool_overrides": {"exact_name": {"name": "renamed"}},
        })
        assert response.status_code == 200, response.text

        renamed = {
            "name": "renamed", "inputSchema": {"type": "object"},
            "_meta": {"io.mcpelevator/upstream": {"name": "exact_name"}},
        }
    mcp_bridge(monkeypatch, echo, tools=[renamed])
    with gateway(server) as client:
        run = client.post(f"{path}/run")
        assert run.json().get("failure") == "target"

        response = client.patch(f"/api/servers/{server['id']}", json={
            "tool_overrides": {"exact_name": {"name": "renamed", "aliases": ["exact_name"]}},
        })
        assert response.status_code == 200, response.text
    with gateway(server) as client:
        assert client.post(f"{path}/run").json()["status"] == "passed"
        assert client.get(path).json()["tool_name"] == "exact_name"



@pytest.mark.parametrize(("output_schema", "expected"), [
    ({"type": "object", "properties": {"sample": {"type": "integer"}}}, "schema"),
    ({"type": "object"}, "assertion"),
])
def test_mismatches_distinguish_schema_and_assertion_failures(monkeypatch, output_schema, expected):
    async def mismatch(params):
        return {"content": [], "structuredContent": {"sample": "wrong"}}

    mcp_bridge(monkeypatch, mismatch, tools=[{
        "name": "exact_name", "inputSchema": {"type": "object"}, "outputSchema": output_schema,
    }])
    with gateway() as client:
        server, path = create_case_target(client)
    with gateway(server) as client:
        save_sample(client, path)
        response = client.post(f"{path}/run")
        assert response.json().get("failure") == expected



def test_deadline_keeps_an_unacknowledged_write_from_running_again(monkeypatch):
    changes = []

    async def write_then_lose_ack(params):
        changes.append(params["arguments"]["sample"])
        await asyncio.sleep(5)

    mcp_bridge(monkeypatch, write_then_lose_ack)
    with gateway() as client:
        server, path = create_case_target(client)
    with gateway(server) as client:
        save_sample(client, path, timeout_s=1)
        run = client.post(f"{path}/run")
        assert (run.json()["status"], run.json()["failure"]) == ("unknown", "deadline")
    with gateway(server) as client:
        assert client.post(f"{path}/run").status_code == 409
    assert changes == ["fixture-only"]


def test_run_checks_current_direct_route_authorization(monkeypatch):
    async def echo(params):
        return {"content": [], "structuredContent": {"sample": "fixture-only"}}

    mcp_bridge(monkeypatch, echo)
    with gateway() as client:
        server, path = create_case_target(client)
    with gateway(server) as client:
        save_sample(client, path)
        response = client.patch(f"/api/servers/{server['id']}", json={"auth_provider": "bearer"})
        assert response.status_code == 200, response.text
    with gateway(server) as client:
        denied = client.post(f"{path}/run")
        assert denied.status_code == 403, denied.text



def test_redirect_after_dispatch_does_not_replay_the_write(monkeypatch):
    writes = []

    async def redirect_after_write(params):
        writes.append(params["arguments"]["sample"])
        if len(writes) == 1:
            return httpx2.Response(307, headers={"Location": "/mcp/"})
        return {"content": [], "structuredContent": {"sample": "fixture-only"}}

    mcp_bridge(monkeypatch, redirect_after_write)
    with gateway() as client:
        server, path = create_case_target(client)
    with gateway(server) as client:
        save_sample(client, path)
        run = client.post(f"{path}/run").json()
        assert (run["status"], run["failure"], writes) == ("unknown", "transport", ["fixture-only"])



def test_transfer_removes_the_prior_owners_case_even_if_transferred_back(monkeypatch):
    async def unexpected_call(params):
        pytest.fail("an inaccessible case reached the MCP bridge")

    mcp_bridge(monkeypatch, unexpected_call)
    with gateway() as client:
        server, path = create_case_target(client)
        member = client.post("/api/users", json={"name": f"Member {uuid4()}", "role": "member"})
        assert member.status_code == 201, member.text
        owner_id = member.json()["id"]
    with gateway(server) as client:
        save_sample(client, path)
        server_path = f"/api/servers/{server['id']}"
        assert client.patch(server_path, json={"owner_id": owner_id}).status_code == 200
        assert client.post(f"{path}/run").status_code == 404
        assert client.patch(server_path, json={"owner_id": None}).status_code == 200
        assert client.get(path).status_code == 404



@pytest.mark.parametrize(("reply", "failure"), [
    ({"content": [{"type": "text", "text": "fixture failed"}], "isError": True}, "tool"),
    ({"error": {"code": -32602, "message": "fixture rejected the request"}}, "protocol"),
])
def test_mcp_tool_and_protocol_failures_are_distinct(monkeypatch, reply, failure):
    async def fail(params):
        return reply

    mcp_bridge(monkeypatch, fail)
    with gateway() as client:
        server, path = create_case_target(client)
    with gateway(server) as client:
        save_sample(client, path)
        run = client.post(f"{path}/run").json()
        assert (run["status"], run["failure"]) == ("failed", failure)
