"""Real loopback delivery check for the exporter's HTTP boundary."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from fastapi.testclient import TestClient

from app.main import app
from conftest import LOOPBACK, create_server


def _server(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def test_hourly_export_reaches_an_external_loopback_receiver():
    received = []
    delivered = threading.Event()

    class Bridge(BaseHTTPRequestHandler):
        def do_POST(self):
            message = json.loads(self.rfile.read(int(self.headers["content-length"])))
            body = json.dumps({
                "jsonrpc": "2.0", "id": message["id"], "result": {"content": []},
            }).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    class Observer(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            delivered.set()
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_):
            pass

    bridge, bridge_thread = _server(Bridge)
    observer, observer_thread = _server(Observer)
    try:
        with TestClient(app, headers=LOOPBACK) as client:
            server = create_server(client, name="loopback export", auth="none")
            try:
                app.state.supervisor.endpoint = lambda slug: ("127.0.0.1", bridge.server_port)
                assert client.put("/api/usage/export", json={
                    "url": f"http://127.0.0.1:{observer.server_port}/usage",
                }).status_code == 200
                call = {
                    "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                    "params": {"name": "lookup", "arguments": {"private": "must-not-leak"}},
                }
                assert client.post(f"/s/{server['slug']}/mcp", json=call).status_code == 200
                assert client.get("/api/usage/outcomes", params={"server_id": server["id"]}).status_code == 200
                assert delivered.wait(3), "loopback observer received no export"
                assert received[0]["counts"]
                assert "must-not-leak" not in json.dumps(received[0])
            finally:
                client.delete(f"/api/servers/{server['id']}")
                client.delete("/api/usage/export")
    finally:
        for listener, thread in ((bridge, bridge_thread), (observer, observer_thread)):
            listener.shutdown()
            listener.server_close()
            thread.join(timeout=1)
