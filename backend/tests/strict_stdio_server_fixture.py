"""A minimal raw JSON-RPC stdio MCP server that, like the official Go SDK, rejects a
second ``initialize`` on the same connection with ``duplicate "initialize" received``,
and refuses any other request sent before negotiation. In dual-era mode, a
successful modern discovery also establishes the connection.

The Python/TS SDKs tolerate a re-initialize, so they can't catch a bridge that
re-handshakes a kept-alive stdio child; this fixture can."""

from __future__ import annotations

import json
import sys

protocol = None

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    if "id" not in msg:
        continue  # notifications (notifications/initialized, cancellations, ...)
    method, rid = msg.get("method"), msg["id"]
    if method == "server/discover" and "dual-era" in sys.argv:
        protocol = "modern"
        out = {
            "jsonrpc": "2.0", "id": rid,
            "result": {
                "supportedVersions": ["2026-07-28", "2025-11-25"],
                "capabilities": {"tools": {}},
            },
        }
    elif method == "initialize":
        if protocol is not None:
            reply = {"code": 0, "message": 'duplicate "initialize" received'}
            out = {"jsonrpc": "2.0", "id": rid, "error": reply}
        else:
            protocol = "legacy"
            out = {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "protocolVersion": msg["params"]["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "strict", "version": "0"},
                },
            }
    elif protocol is None:
        out = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32600, "message": "not initialized"}}
    elif method == "tools/list":
        tool = {"name": "ping", "inputSchema": {"type": "object"}}
        out = {"jsonrpc": "2.0", "id": rid, "result": {"tools": [tool]}}
    elif method == "tools/call":
        content = [{"type": "text", "text": "pong"}]
        out = {"jsonrpc": "2.0", "id": rid, "result": {"content": content}}
    elif method == "ping":
        out = {"jsonrpc": "2.0", "id": rid, "result": {}}
    else:
        out = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": method}}
    if protocol == "modern" and "result" in out:
        out["result"]["resultType"] = "complete"
        if method in ("server/discover", "tools/list"):
            out["result"].update(ttlMs=0, cacheScope="private")
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
