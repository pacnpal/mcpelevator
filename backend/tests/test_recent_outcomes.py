"""Recent observations as seen by a Server operator on the Usage page."""

from test_direct_outcomes import call, direct  # noqa: F401 (shared gateway fixture)

TOOL_ERROR = b'{"jsonrpc":"2.0","id":7,"result":{"content":[{"type":"text","text":"private result"}],"isError":true}}'
UNKNOWN = b'{"jsonrpc":"2.0","id":8,"result":{"content":[]}}'


def recent(pair, **kwargs):
    client, server = pair
    return client.get("/api/usage/outcomes/recent", params={"server_id": server["id"]}, **kwargs)


def test_recent_failure_exposes_only_incident_metadata(direct):
    call(direct, TOOL_ERROR)
    response = recent(direct)
    assert response.status_code == 200
    [entry] = response.json()["entries"]
    assert set(entry) == {"time", "tool", "category", "elapsed_ms", "correlation_id"}
    assert (entry["tool"], entry["category"]) == ("sample", "tool_error")
    assert entry["elapsed_ms"] >= 0
    assert "private result" not in response.text


def test_counts_unknown_separately_from_failures(direct):
    call(direct, TOOL_ERROR)
    call(direct, UNKNOWN)
    call(direct, b'{"jsonrpc":"2.0","id":7,"result":{"content":[]}}')
    result = recent(direct).json()
    assert [e["category"] for e in result["entries"]] == ["unknown", "tool_error"]
    assert (result["failures"], result["unknown"]) == (1, 1)


def test_latest_hundred_share_one_limit_across_categories(direct):
    client, server = direct
    call(direct, TOOL_ERROR)
    for rpc_id in range(8, 108):
        reply = client.post(f"/s/{server['slug']}/mcp", json={
            "jsonrpc": "2.0", "id": rpc_id, "method": "tools/call", "params": {"name": "sample"},
        })
        assert reply.status_code == 200
    result = recent(direct).json()
    assert (result["failures"], result["unknown"]) == (0, 100)
    assert [e["correlation_id"] for e in result["entries"]] == [str(i) for i in range(107, 7, -1)]


def test_entries_expire_individually_at_24_hours(direct, monkeypatch):
    import time

    now = 1_800_000_003
    monkeypatch.setattr(time, "time", lambda: now)
    call(direct, TOOL_ERROR)
    now += 1
    call(direct, UNKNOWN)
    assert len(recent(direct).json()["entries"]) == 2
    now += 86_399
    assert [e["category"] for e in recent(direct).json()["entries"]] == ["unknown"]


def test_transfer_starts_new_owner_with_empty_history(direct):
    from test_ownership import _reset, _setup

    client, server = direct
    try:
        admin, member, uid = _setup(client)
        call(direct, TOOL_ERROR)
        assert recent(direct, headers=member).status_code == 404
        assert recent(direct, headers=admin).json()["failures"] == 1
        response = client.patch(f"/api/servers/{server['id']}", json={"owner_id": uid}, headers=admin)
        assert response.status_code == 200
        assert recent(direct, headers=member).json()["entries"] == []
    finally:
        _reset()


def test_late_completion_after_transfer_back_cannot_repopulate_history(direct):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    import httpx
    from app.main import app
    from test_direct_outcomes import Chunks
    from test_ownership import _reset, _setup

    client, server = direct
    dispatched, release = Event(), Event()

    async def delayed(request):
        dispatched.set()
        assert await asyncio.to_thread(release.wait, 10)
        return httpx.Response(200, headers={"content-type": "application/json"}, stream=Chunks([TOOL_ERROR]))

    try:
        admin, _, uid = _setup(client)
        app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(delayed))
        with ThreadPoolExecutor(max_workers=1) as pool:
            late = pool.submit(client.post, f"/s/{server['slug']}/mcp", json={
                "jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "old"},
            })
            try:
                assert dispatched.wait(5)
                for owner in (uid, None):
                    transfer = client.patch(f"/api/servers/{server['id']}", json={"owner_id": owner}, headers=admin)
                    assert transfer.status_code == 200
            finally:
                release.set()
            assert late.result().content == TOOL_ERROR
        call(direct, TOOL_ERROR)
        assert [e["tool"] for e in recent(direct, headers=admin).json()["entries"]] == ["sample"]
    finally:
        _reset()


def test_caller_text_and_query_strings_are_omitted_from_recent_metadata(direct):
    client, server = direct
    call(direct, TOOL_ERROR)
    response = client.post(f"/s/{server['slug']}/mcp?key=private-url", json={
        "jsonrpc": "2.0", "id": "private-correlation", "method": "tools/call",
        "params": {"name": "lookup?token=private-tool", "arguments": {"input": "private-input"}},
    })
    assert response.content == TOOL_ERROR
    entry = recent(direct).json()["entries"][0]
    assert (entry["tool"], entry["correlation_id"]) == ("(other tools)", None)
    assert "private" not in str(entry)


def test_recent_unknown_includes_elapsed_time_without_confirming_a_duration(direct):
    from test_direct_outcomes import report

    call(direct, UNKNOWN)
    entry = recent(direct).json()["entries"][0]
    assert isinstance(entry["elapsed_ms"], int) and entry["elapsed_ms"] >= 0
    assert report(direct)["summary"][0]["p95_ms"] is None


def test_fresh_gateway_reads_batch_flushed_at_shutdown():
    import subprocess
    import sys
    from textwrap import dedent

    from fastapi.testclient import TestClient
    from app.main import app
    from conftest import LOOPBACK

    # The producer exits without reading Usage. Nothing in its queue or process
    # can help the next gateway answer the operator.
    producer = dedent("""
        import sys
        sys.path.insert(0, 'tests')
        from test_direct_outcomes import TestClient, app, call, create_server, LOOPBACK
        from test_recent_outcomes import TOOL_ERROR
        with TestClient(app, headers=LOOPBACK) as client:
            server = create_server(client, name='persisted-incident', auth='none')
            app.state.supervisor.endpoint = lambda slug: ('bridge', 80)
            call((client, server), TOOL_ERROR)
            print(server['id'])
    """)
    server_id = subprocess.check_output([sys.executable, "-c", producer], text=True).strip().splitlines()[-1]
    with TestClient(app, headers=LOOPBACK) as client:
        try:
            response = recent((client, {"id": server_id}))
            assert response.headers["cache-control"] == "no-store"
            [entry] = response.json()["entries"]
            assert (entry["category"], entry["correlation_id"]) == ("tool_error", "7")
        finally:
            client.delete(f"/api/servers/{server_id}")


def test_queue_pressure_keeps_only_observations_the_batch_accepted(monkeypatch, request):
    from app.outcomes import store
    from test_direct_outcomes import report

    # Hold the periodic timer until the operator reads, so CPU speed cannot
    # split this burst across flush intervals.
    monkeypatch.setattr(store, "FLUSH_SECONDS", 3600)
    pair = request.getfixturevalue("direct")
    client, server = pair
    call(pair, TOOL_ERROR)
    for rpc_id in range(8, 264):
        reply = client.post(f"/s/{server['slug']}/mcp", json={
            "jsonrpc": "2.0", "id": rpc_id, "method": "tools/call", "params": {"name": "sample"},
        })
        assert reply.content == TOOL_ERROR
    result = recent(pair).json()
    assert (len(result["entries"]), result["entries"][0]["correlation_id"]) == (100, "262")
    assert report(pair)["dropped"] == 1
