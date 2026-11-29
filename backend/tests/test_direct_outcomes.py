"""Direct MCP traffic observed from the operator's Usage API."""

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app
from conftest import LOOPBACK, create_server


class Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


@pytest.fixture
def direct():
    with TestClient(app, headers=LOOPBACK) as client:
        server = create_server(client, name="outcome", auth="none")
        app.state.supervisor.endpoint = lambda slug: ("bridge", 80)
        try:
            yield client, server
        finally:
            client.delete(f"/api/servers/{server['id']}")


def call(direct, *chunks, media="application/json", status=200):
    client, server = direct
    def upstream(request):
        return httpx.Response(status, headers={"content-type": media}, stream=Chunks(chunks))

    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    response = client.post(f"/s/{server['slug']}/mcp", json={
        "jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "sample"}
    })
    assert response.status_code == status
    assert response.content == b"".join(chunks)


def report(direct):
    client, server = direct
    response = client.get("/api/usage/outcomes", params={"server_id": server["id"]})
    assert response.status_code == 200
    return response.json()


def test_tool_error_over_http_200(direct):
    call(direct, b'{"jsonrpc":"2.0","id":7,"result":{"content":[],"isError":true}}')
    assert report(direct)["hours"][0]["counts"] == {"tool_error": 1}


def test_fragmented_sse_reports_only_matching_completed_events(direct):
    call(direct, b': ping\r\n\r\n', b'data: {"jsonrpc":"2.0","id":99,"result":{"content":[]}}\r\n\r\n',
         b'data: {"jsonrpc":"2.0","id":7,"res', b'ult":{"resultType":"input_required"}}\r\n\r\n',
         media="text/event-stream")
    call(direct, b'data: {"jsonrpc":"2.0","id":7,"result":{"content":[]}}\n', media="text/event-stream")
    call(direct, b'{"jsonrpc":"2.0","id":7,"result":{"task":{"taskId":"abc","status":"working"}}}')
    call(direct, b'{"jsonrpc":"2.0","id":7,"result":{"structuredContent":{"value":42},"content":[]}}')
    row = report(direct)["hours"][0]
    assert row["counts"] == {"input_required": 1, "unknown": 1, "accepted": 1, "complete": 1}
    assert (row["confirmed"], row["attempts"], row["failures"]) == (1, 4, 0)
    assert row["p95_ms"] >= row["p50_ms"] >= 0
    assert row["activation_p95_ms"] is None


@pytest.mark.parametrize(("code", "kind"), [
    (-32602, "protocol_error"), (-32800, "cancelled"), (-32001, "deadline"),
])
def test_matching_protocol_errors_keep_their_category(direct, code, kind):
    import json
    call(direct, json.dumps({"jsonrpc": "2.0", "id": 7,
         "error": {"code": code, "message": "private failure text"}}).encode())
    assert report(direct)["hours"][0]["counts"] == {kind: 1}
    assert "private failure text" not in str(report(direct))


def test_refusal_before_dispatch_does_not_invent_a_tool_call(direct):
    client, server = direct
    app.state.supervisor.endpoint = lambda slug: None
    response = client.post(f"/s/{server['slug']}/mcp", content=b"refused before body read")
    assert response.status_code == 503
    row = report(direct)["hours"][0]
    assert (row["counts"], row["attempts"], row["tool"]) == ({"refused": 1}, 0, None)


def test_stalled_export_reports_loss_and_serving_recovers(direct):
    import sqlite3
    from app.config import get_settings

    success = b'{"jsonrpc":"2.0","id":7,"result":{"content":[]}}'
    call(direct, success)
    assert report(direct)["hours"][0]["confirmed"] == 1
    # Hold the external exporter destination's write lock across a batch.
    with sqlite3.connect(get_settings().data_dir / "outcomes.db") as db:
        db.execute("BEGIN IMMEDIATE")
        call(direct, success)
        assert report(direct)["dropped"] == 1
    call(direct, success)
    result = report(direct)
    assert (result["hours"][0]["confirmed"], result["dropped"]) == (2, 1)


def test_task_extension_handle_is_an_accepted_call(direct):
    call(direct, b'{"jsonrpc":"2.0","id":7,"result":{"resultType":"task","taskId":"task-7",'
                 b'"status":"working","createdAt":"2026-11-29T12:00:00Z",'
                 b'"lastUpdatedAt":"2026-11-29T12:00:00Z","ttlMs":60000}}')
    assert report(direct)["hours"][0]["counts"] == {"accepted": 1}


def test_server_hour_combines_tools_and_excludes_refused_posts_from_attempts(direct):
    client, server = direct
    call(direct, b'{"jsonrpc":"2.0","id":7,"result":{"content":[],"isError":true}}')
    client.post(f"/s/{server['slug']}/mcp", json={
        "jsonrpc": "2.0", "id": 42, "method": "tools/call", "params": {"name": "second"}
    })  # The bridge replied with id 7, so completion is unknown.
    app.state.supervisor.endpoint = lambda slug: None
    client.post(f"/s/{server['slug']}/mcp")
    row = report(direct)["summary"][0]
    assert (row["confirmed"], row["attempts"], row["failures"]) == (1, 2, 1)
    assert row["counts"] == {"tool_error": 1, "unknown": 1, "refused": 1}


def test_uninspected_batch_reported_separately_from_direct_attempts(direct):
    client, server = direct
    call(direct, b'{"jsonrpc":"2.0","id":7,"result":{"content":[]}}')
    msg = {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "sample"}}
    assert client.post(f"/s/{server['slug']}/mcp", json=[msg]).status_code == 200
    assert report(direct)["summary"][0]["counts"] == {"complete": 1, "uninspected": 1}


def test_proxy_delivers_first_sse_chunk_before_the_bridge_can_finish(direct):
    import asyncio

    client, server = direct
    delivered = asyncio.Event()
    first = b": still working\n\n"
    final = b'data: {"jsonrpc":"2.0","id":7,"result":{"content":[]}}\n\n'

    class Gated(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield first
            await asyncio.wait_for(delivered.wait(), 2)
            yield final

    async def observe_send(scope, receive, send):
        async def forward(message):
            await send(message)
            if message.get("body") == first:
                delivered.set()
        await app(scope, receive, forward)

    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=Gated()
    )))
    # Reuse the running app's lifespan; this client adds a downstream ASGI witness.
    response = TestClient(observe_send, headers=LOOPBACK).post(f"/s/{server['slug']}/mcp", json={
        "jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "sample"}
    })
    assert response.content == first + final
    assert report(direct)["summary"][0]["confirmed"] == 1


def test_member_cannot_read_another_servers_outcomes(direct):
    from test_ownership import _reset, _setup

    client, server = direct
    call(direct, b'{"jsonrpc":"2.0","id":7,"result":{"content":[]}}')
    try:
        admin, member, _ = _setup(client)
        url = f"/api/usage/outcomes?server_id={server['id']}"
        assert client.get(url, headers=member).status_code == 404
        assert client.get(url).status_code == 401
        result = client.get(url, headers=admin)
        assert result.headers["cache-control"] == "no-store"
        assert result.json()["summary"][0]["confirmed"] == 1
    finally:
        _reset()


def test_unavailable_exporter_still_exposes_scoped_loss(direct, tmp_path, monkeypatch):
    from app.config import get_settings

    # Point only this fixture at a path that cannot be opened as a database.
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    (tmp_path / "outcomes.db").mkdir()
    call(direct, b'{"jsonrpc":"2.0","id":7,"result":{"content":[]}}')
    result = report(direct)
    assert (result["history_available"], result["dropped"]) == (False, 1)


def test_cancellation_request_is_distinct_from_an_observed_cancellation(direct):
    client, server = direct
    call(direct, b'{"jsonrpc":"2.0","id":7,"error":{"code":-32800,"message":"Cancelled"}}')
    client.post(f"/s/{server['slug']}/mcp", json={
        "jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}
    })
    row = report(direct)["summary"][0]
    assert row["counts"] == {"cancelled": 1, "cancellation_requested": 1}
    assert (row["confirmed"], row["attempts"]) == (1, 1)


def test_transport_deadline_has_no_confirmed_duration(direct):
    call(direct, b"gateway timeout", status=504, media="text/plain")
    row = report(direct)["summary"][0]
    assert row["counts"] == {"deadline": 1}
    assert (row["confirmed"], row["attempts"], row["p95_ms"]) == (0, 1, None)
