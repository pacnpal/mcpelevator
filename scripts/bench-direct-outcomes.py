"""From backend/: PYTHONPATH=.:tests .venv/bin/python ../scripts/bench-direct-outcomes.py

Use the same script on the parent and feature revisions. Pass --pressure on
the feature revision to exercise a burst larger than the export queue.
"""

import argparse
import math
import os
import tempfile
import time
import tracemalloc

import httpx
from fastapi.testclient import TestClient

RESULT = b'data: {"jsonrpc":"2.0","id":1,"result":{"content":[]}}\n\n'
PING = b": ping\n\n"


class Chunks(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield PING
        yield RESULT


def upstream(request):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Chunks())


def run(pressure):
    from conftest import LOOPBACK, create_server
    from app.main import app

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

    with TestClient(timed) as client:
        server = create_server(client, name="outcome-benchmark", auth="none")
        app.state.supervisor.endpoint = lambda slug: ("fixture", 80)
        app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        calls = 300 if pressure else 110
        for i in range(calls):
            if i == 10:
                first.clear()
                end.clear()
                tracemalloc.start()
            response = client.post(f"/s/{server['slug']}/mcp", headers=LOOPBACK, json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "sample"}
            })
            assert response.content == PING + RESULT
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()

        def p95(values):
            return sorted(values)[math.ceil(.95 * len(values)) - 1]

        print(f"n={len(first)} first_body_p95_ms={p95(first):.3f} "
              f"end_p95_ms={p95(end):.3f} traced_peak_KiB={peak / 1024:.1f}")
        if pressure:
            report = client.get("/api/usage/outcomes", headers=LOOPBACK,
                                params={"server_id": server["id"]}).json()
            confirmed = sum(row["confirmed"] for row in report["summary"])
            attempts = sum(row["attempts"] for row in report["summary"])
            print(f"served={calls} confirmed={confirmed} attempts={attempts} dropped={report['dropped']}")
            assert attempts == calls == confirmed + report["dropped"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pressure", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        os.environ.update(MCPE_DATA_DIR=directory, MCPE_DB_PATH=os.path.join(directory, "mcpelevator.db"),
                          MCPE_CONTROL_MCP="false", MCPE_CATALOG_MIRROR="false")
        run(args.pressure)
