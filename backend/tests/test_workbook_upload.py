"""Exercise the pinned experimental profile over its public HTTP/MCP boundary."""

import asyncio
import json

import pytest
from app import db, workbook_upload
from app.config import get_settings
from app.db import get_engine
from app.main import create_app
from app.registry import service
from app.supervisor.supervisor import Supervisor
from conftest import LOOPBACK, mint_token
from fastapi.testclient import TestClient
from sqlmodel import Session

EXTENSION = "io.modelcontextprotocol/files"
CAPABILITIES = {"io.modelcontextprotocol/clientCapabilities": {"extensions": {EXTENSION: {"upload": {}}}}}
TOOL = "inspect_selected_workbook"


@pytest.fixture
def workbook_peer(monkeypatch, tmp_path):
    async def parked(_supervisor):
        await asyncio.Event().wait()

    with monkeypatch.context() as isolated:
        isolated.setenv("MCPE_DATA_DIR", str(tmp_path / "gateway"))
        isolated.setattr(db, "_engine", None)
        isolated.setattr(Supervisor, "run_forever", parked)
        get_settings.cache_clear()
        db.init_db()
        with Session(get_engine()) as session:
            service.ensure_builtin(session)

        def open_peer(enabled):
            isolated.setenv("MCPE_EXPERIMENTAL_WORKBOOK_UPLOADS", str(enabled))
            get_settings.cache_clear()
            return TestClient(create_app(), client=("127.0.0.1", 42700))

        yield open_peer
        get_engine().dispose()
    get_settings.cache_clear()


def login(client, name):
    admin = {**LOOPBACK, "Authorization": f"Bearer {mint_token('control')}"}
    user = client.post("/api/users", json={"name": name, "role": "member"}, headers=admin)
    assert user.status_code == 201, user.text
    issued = client.post(f"/api/users/{user.json()['id']}/credentials", headers=admin)
    assert issued.status_code == 201, issued.text
    return {**LOOPBACK, "Authorization": f"Bearer {issued.json()['token']}"}


def rpc(client, headers, method, params=None, *, meta=CAPABILITIES, rpc_id=1, expected_status=200):
    payload = {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
            **meta,
        },
        **(params or {}),
    }
    request_headers = {
        **headers,
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": method,
    }
    if name := payload.get("name") or payload.get("uri"):
        request_headers["Mcp-Name"] = name
    response = client.post(
        "/api/mcp", headers=request_headers,
        json={"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": payload},
    )
    assert response.status_code == expected_status, response.text
    if response.headers["content-type"].startswith("application/json"):
        return response.json()
    return next(json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:"))


def test_profile_advertises_upload_only_after_operator_and_client_opt_in(workbook_peer):
    with workbook_peer(False) as client:
        caller = login(client, "workbook-discovery")
        capabilities = rpc(client, caller, "server/discover")["result"]["capabilities"]
        assert EXTENSION not in capabilities.get("extensions", {})

    with workbook_peer(True) as client:
        ordinary = rpc(client, caller, "server/discover", meta={})["result"]["capabilities"]
        assert EXTENSION not in ordinary.get("extensions", {})
        negotiated = rpc(client, caller, "server/discover")["result"]["capabilities"]
        assert negotiated["extensions"][EXTENSION] == {"upload": {}}


def test_metadata_only_call_requests_a_fixed_out_of_band_target(workbook_peer):
    with workbook_peer(True) as client:
        caller = login(client, "workbook-offer")
        ordinary = rpc(client, caller, "tools/list", meta={})["result"]["tools"]
        assert TOOL not in {tool["name"] for tool in ordinary}
        available = rpc(client, caller, "tools/list")["result"]["tools"]
        selected = next(tool for tool in available if tool["name"] == TOOL)
        assert selected["inputSchema"]["properties"]["workbook"]["x-mcp-file"]["accept"] == [XLSX]

        response = rpc(client, caller, "tools/call", file_call(5, "A" * 43))
        assert response["result"]["resultType"] == "upload_required"
        [target] = response["result"]["uploads"]
        assert {key: target[key] for key in ("fileId", "path", "credentials", "method")} == {
            "fileId": "selected-1", "path": "/uploads", "credentials": "include", "method": "PUT",
        }
        assert "url" not in target
        assert response["result"]["requestState"]
        assert "content" not in response["result"]


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def file_call(size, digest):
    return {"name": TOOL, "arguments": {"workbook": {
        "id": "selected-1", "name": "synthetic.xlsx", "mimeType": XLSX, "size": size,
        "digest": {"algorithm": "sha-256", "value": digest},
    }}}


@pytest.fixture
def selected_workbook(tmp_path):
    from base64 import urlsafe_b64encode
    from hashlib import sha256

    from workbook_fixture import write_workbook

    path = tmp_path / "synthetic.xlsx"
    write_workbook(path)
    selected = path.read_bytes()
    digest = urlsafe_b64encode(sha256(selected).digest()).decode().rstrip("=")
    return selected, file_call(len(selected), digest)


def begin(client, caller, call):
    offer = rpc(client, caller, "tools/call", call)["result"]
    state = offer["requestState"]
    [target] = offer["uploads"]
    return state, target


def send_workbook(client, caller, target, selected):
    assert target["path"] == "/uploads" and target["credentials"] == "include"
    return client.put("/api/mcp" + target["path"], headers={**caller, **target["headers"]}, content=selected)


def test_selected_workbook_bytes_travel_only_in_the_http_put(workbook_peer, selected_workbook):
    selected, call = selected_workbook
    with workbook_peer(True) as client:
        caller = login(client, "workbook-selected")
        state, target = begin(client, caller, call)
        uploaded = send_workbook(client, caller, target, selected)
        assert uploaded.status_code == 204, uploaded.text
        reply = rpc(client, caller, "tools/call", {**call, "requestState": state}, rpc_id=2)["result"]
        assert reply["resultType"] == "complete"
        assert not reply.get("isError", False)
        assert reply["content"][0]["text"] == "Verified one selected XLSX workbook."
        assert "data" not in call["arguments"]["workbook"]
        assert state not in json.dumps(reply) and target["headers"]["X-MCPE-Upload-Token"] not in json.dumps(reply)


def test_plain_resource_reads_the_receipt_without_the_files_extension(workbook_peer, selected_workbook):
    selected, call = selected_workbook
    with workbook_peer(True) as client:
        caller = login(client, "workbook-artifact")
        state, target = begin(client, caller, call)
        assert send_workbook(client, caller, target, selected).status_code == 204
        reply = rpc(client, caller, "tools/call", {**call, "requestState": state}, rpc_id=2)["result"]
        [link] = [block for block in reply["content"] if block["type"] == "resource_link"]
        report = rpc(client, caller, "resources/read", {"uri": link["uri"]}, meta={})["result"]
        assert report["contents"] == [{
            "uri": link["uri"], "mimeType": "text/plain", "text": "Verified one selected XLSX workbook.",
        }]


def test_retry_keeps_the_negotiated_file_profile(workbook_peer, selected_workbook):
    selected, call = selected_workbook
    with workbook_peer(True) as client:
        caller = login(client, "workbook-negotiation-retry")
        state, target = begin(client, caller, call)
        assert send_workbook(client, caller, target, selected).status_code == 204
        changed = {
            "io.modelcontextprotocol/clientCapabilities": {
                "extensions": {EXTENSION: {"upload": {}, "download": {}}},
            }
        }
        retry = rpc(
            client, caller, "tools/call", {**call, "requestState": state}, meta=changed, rpc_id=2,
            expected_status=400,
        )
        assert retry["error"]["code"] == -32602


def test_transfer_and_retry_belong_to_the_original_login(workbook_peer, selected_workbook):
    selected, call = selected_workbook
    with workbook_peer(True) as client:
        caller = login(client, "workbook-owner")
        other = login(client, "workbook-other")
        state, target = begin(client, caller, call)
        assert send_workbook(client, other, target, selected).status_code == 404
        assert send_workbook(client, caller, target, selected).status_code == 204

        retry = {**call, "requestState": state}
        denied = rpc(client, other, "tools/call", retry, rpc_id=2, expected_status=400)
        assert denied["error"]["code"] == -32602
        completed = rpc(client, caller, "tools/call", retry, rpc_id=3)["result"]
        locator = next(block["uri"] for block in completed["content"] if block["type"] == "resource_link")
        denied_receipt = rpc(client, other, "resources/read", {"uri": locator}, meta={})
        assert denied_receipt["error"]["code"] == -32002


def test_transfer_target_and_retry_belong_to_the_original_destination(workbook_peer, selected_workbook):
    selected, call = selected_workbook
    with workbook_peer(True) as client:
        caller = login(client, "workbook-destination")
        wrong_origin = {**caller, "host": "localhost"}
        state, target = begin(client, caller, call)
        assert send_workbook(client, wrong_origin, target, selected).status_code == 404
        assert send_workbook(client, caller, target, selected).status_code == 204

        retry = {**call, "requestState": state}
        denied = rpc(client, wrong_origin, "tools/call", retry, rpc_id=2, expected_status=400)
        assert denied["error"]["code"] == -32602
        assert rpc(client, caller, "tools/call", retry, rpc_id=3)["result"]["resultType"] == "complete"


def test_expired_transfer_rejects_bytes_and_retry(workbook_peer, selected_workbook, monkeypatch):
    selected, call = selected_workbook
    with workbook_peer(True) as client:
        caller = login(client, "workbook-expiry")
        state, target = begin(client, caller, call)
        past_deadline = workbook_upload.monotonic() + 61
        monkeypatch.setattr(workbook_upload, "monotonic", lambda: past_deadline)
        assert send_workbook(client, caller, target, selected).status_code == 410
        refused = rpc(
            client, caller, "tools/call", {**call, "requestState": state}, rpc_id=2, expected_status=400,
        )
        assert refused["error"]["code"] == -32602


def test_unconfirmed_bytes_cannot_complete_the_workbook_tool(workbook_peer, selected_workbook):
    selected, call = selected_workbook
    with workbook_peer(True) as client:
        caller = login(client, "workbook-digest")
        state, target = begin(client, caller, call)
        changed = bytes([selected[0] ^ 1]) + selected[1:]
        assert send_workbook(client, caller, target, changed).status_code == 422
        result = rpc(client, caller, "tools/call", {**call, "requestState": state}, rpc_id=2)["result"]
        assert result["isError"]
        assert result["content"][0]["text"] == "Selected workbook bytes have not arrived."


def test_consumed_upload_cannot_be_written_or_run_again(workbook_peer, selected_workbook):
    selected, call = selected_workbook
    with workbook_peer(True) as client:
        caller = login(client, "workbook-once")
        state, target = begin(client, caller, call)
        assert send_workbook(client, caller, target, selected).status_code == 204
        retry = {**call, "requestState": state}
        assert rpc(client, caller, "tools/call", retry, rpc_id=2)["result"]["resultType"] == "complete"
        assert send_workbook(client, caller, target, selected).status_code == 404
        repeated = rpc(client, caller, "tools/call", retry, rpc_id=3, expected_status=400)
        assert repeated["error"]["code"] == -32602


def test_inline_bytes_are_rejected_without_issuing_a_transfer(workbook_peer, selected_workbook):
    _, call = selected_workbook
    call["arguments"]["workbook"]["data"] = "UEs="
    with workbook_peer(True) as client:
        caller = login(client, "workbook-inline")
        result = rpc(client, caller, "tools/call", call)["result"]
        assert result["resultType"] == "complete" and result["isError"]
        assert "uploads" not in result


def test_legacy_initialize_does_not_advertise_workbook_upload(workbook_peer):
    with workbook_peer(True) as client:
        caller = login(client, "workbook-legacy")
        reply = client.post(
            "/api/mcp",
            headers={**caller, "Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {"extensions": {EXTENSION: {"upload": {}}}},
                "clientInfo": {"name": "workbook-test", "version": "1"},
            }},
        )
        assert reply.status_code == 200, reply.text
        envelope = next(json.loads(line[5:]) for line in reply.text.splitlines() if line.startswith("data:"))
        assert EXTENSION not in envelope["result"]["capabilities"].get("extensions", {})


def test_plain_client_keeps_the_existing_resource_template_list(workbook_peer):
    with workbook_peer(False) as client:
        caller = login(client, "workbook-ordinary-templates")
        existing = rpc(client, caller, "resources/templates/list", meta={})["result"]["resourceTemplates"]
    with workbook_peer(True) as client:
        templates = rpc(client, caller, "resources/templates/list", meta={})["result"]["resourceTemplates"]
        assert templates == existing
