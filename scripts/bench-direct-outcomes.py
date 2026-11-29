"""From backend/: PYTHONPATH=.:tests .venv/bin/python ../scripts/bench-direct-outcomes.py

Use --observer off/on for a paired measurement. Pass --pressure for a bounded
burst with export held, or --retention for a sweep during a held stream.
"""

import argparse
import asyncio
import json
import math
import os
import tempfile
import time
import tracemalloc
from contextlib import ExitStack
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

RESULT = b'data: {"jsonrpc":"2.0","id":1,"result":{"content":[]}}\n\n'
PING = b": ping\n\n"


class Chunks(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield PING
        yield RESULT


def upstream(request):
    if json.loads(request.content)["method"] == "tools/list":
        return httpx.Response(200, headers={"content-type": "application/json"},
                              stream=httpx.ByteStream(b'{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}'))
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Chunks())


CALL = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "sample"}}


def retention():
    from app.main import app
    from conftest import LOOPBACK, create_server

    with TestClient(app, headers=LOOPBACK) as client:
        server = create_server(client, name="retention", auth="none")
        route = f"/s/{server['slug']}/mcp"
        usage = "/api/usage/outcomes"
        params = {"server_id": server["id"]}
        app.state.supervisor.endpoint = lambda slug: ("fixture", 80)
        app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        assert client.post(route, json=CALL).content == PING + RESULT
        seed = client.get(usage, params=params).raise_for_status().json()["summary"]
        assert len(seed) == 1 and seed[0]["confirmed"] == 1
        chunks = []
        swept = asyncio.Event()

        class HeldResponse(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield PING
                await asyncio.wait_for(swept.wait(), 5)
                yield RESULT

        app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=HeldResponse()
        )))

        async def witness(scope, receive, send):
            async def forward(message):
                await send(message)
                if body := message.get("body"):
                    chunks.append(body)
                    if body == PING:
                        async with httpx.AsyncClient(
                            base_url="http://127.0.0.1", transport=httpx.ASGITransport(app=app)
                        ) as operator:
                            with patch.object(time, "time", return_value=time.time() + 8 * 86400):
                                (await operator.get(usage, params=params)).raise_for_status()
                            # At the original time the read filter would show an unswept row.
                            recorded = (await operator.get(usage, params=params)).raise_for_status().json()
                            assert recorded["history_available"] and recorded["summary"] == []
                            evidence["hours_after_rewind"] = len(recorded["summary"])
                            swept.set()
            await app(scope, receive, forward)

        evidence = {"seed_confirmed": seed[0]["confirmed"]}
        response = TestClient(witness, headers=LOOPBACK).post(route, json=CALL)
        assert response.content == PING + RESULT and chunks == [PING, RESULT]
        row, = client.get(usage, params=params).raise_for_status().json()["summary"]
        assert row["confirmed"] == 1
        return {**evidence, "stream_chunks": len(chunks), "stream_confirmed": row["confirmed"]}


def run(pressure, observer):
    from app.main import app
    from app.outcomes import direct, store
    from conftest import LOOPBACK, create_server

    first = []
    end = []

    async def timed(scope, receive, send):
        if not scope.get("path", "").endswith("/mcp"):
            return await app(scope, receive, send)
        start = time.perf_counter()
        seen = False

        async def forward(message):
            nonlocal seen
            if not seen and message.get("body"):
                seen = True
                first.append(1000 * (time.perf_counter() - start))
            await send(message)

        await app(scope, receive, forward)
        end.append(1000 * (time.perf_counter() - start))

    with ExitStack() as stack:
        if observer == "off":
            stack.enter_context(patch.object(direct, "begin", lambda *args: None))
        if pressure:
            stack.enter_context(patch.object(store, "FLUSH_SECONDS", 3600))
        client = stack.enter_context(TestClient(timed, headers=LOOPBACK))
        server = create_server(client, name="outcome-benchmark", auth="none")
        route = f"/s/{server['slug']}/mcp"
        app.state.supervisor.endpoint = lambda slug: ("fixture", 80)
        app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))

        def coverage():
            report = client.get("/api/usage/outcomes", params={"server_id": server["id"]}).json()
            assert report["history_available"]
            rows = report["summary"]
            return sum(row["confirmed"] for row in rows), report["dropped"], sum(row["attempts"] for row in rows)

        def p95(values):
            return round(sorted(values)[math.ceil(.95 * len(values)) - 1], 3)

        listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        for _ in range(10):
            assert client.post(route, json=listing).json()["result"] == {"tools": []}
            assert client.post(route, json=CALL).content == PING + RESULT
        warm_confirmed, warm_drops, warm_attempts = coverage()
        end.clear()
        for _ in range(100):
            assert client.post(route, json=listing).json()["result"] == {"tools": []}
        discovery_n = len(end)
        discovery_ms = p95(end)
        first.clear()
        end.clear()
        calls = 300 if pressure else 100
        tracemalloc.start()
        for _ in range(calls):
            assert client.post(route, json=CALL).content == PING + RESULT
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        confirmed, dropped, attempts = coverage()
        attempts -= warm_attempts
        confirmed -= warm_confirmed
        dropped -= warm_drops
        assert len(first) == len(end) == calls
        assert confirmed + dropped == attempts == (calls if observer == "on" else 0)
        return {
            "observer": observer, "reported_attempts": attempts,
            "discovery_n": discovery_n, "discovery_p95_ms": discovery_ms,
            "first_body_p95_ms": p95(first), "end_p95_ms": p95(end),
            "traced_peak_KiB": round(peak / 1024, 1),
            "coverage": {"served": calls, "confirmed": confirmed, "dropped": dropped},
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pressure", action="store_true")
    parser.add_argument("--retention", action="store_true")
    parser.add_argument("--observer", choices=("on", "off"), default="on")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        os.environ.update(MCPE_DATA_DIR=directory, MCPE_DB_PATH=os.path.join(directory, "mcpelevator.db"),
                          MCPE_CONTROL_MCP="false", MCPE_CATALOG_MIRROR="false")
        if args.retention:
            print(json.dumps(retention()))
        else:
            print(json.dumps(run(args.pressure, args.observer)))
