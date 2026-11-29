"""Observe the direct MCP exchange without reading ahead of the relay."""

from __future__ import annotations

import json
import threading
import time

import httpx
from mcp.types import CallToolResult

from app.outcomes import store
from app.usage.attribution import MAX_PARSE_BYTES, MAX_TOOL_NAME

MAX_RESPONSE_BYTES = 64 * 1024
_slots = threading.BoundedSemaphore(128)


def _json(body):
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        return None


def refused(server, activation_ms=None, *, route="direct"):
    # Refusal precedes the body read. Attribute a POST, never a guessed tool.
    store.record(
        (server.id, server.owner_id, None), "refused", activation_ms=activation_ms,
        route=route, owner_generation=server.owner_generation,
    )


def dispatch_failure(exc):
    if isinstance(exc, httpx.TimeoutException):
        return "deadline"
    if isinstance(exc, httpx.TransportError):
        return "transport_failure"
    return "unknown"


def begin(server, body, started, activation_ms=None):
    message = _json(body) if len(body) <= MAX_PARSE_BYTES else None
    if not isinstance(message, dict):
        store.record(
            (server.id, server.owner_id, None), "uninspected",
            owner_generation=server.owner_generation,
        )
        return None
    if message.get("jsonrpc") != "2.0":
        return None
    if message.get("method") == "notifications/cancelled":
        params = message.get("params")
        if isinstance(params, dict) and type(params.get("requestId")) in (int, str):
            store.record(
                (server.id, server.owner_id, None), "cancellation_requested",
                owner_generation=server.owner_generation,
            )
        return None
    if message.get("method") != "tools/call":
        return None
    params = message.get("params")
    name = params.get("name") if isinstance(params, dict) else None
    if not isinstance(name, str) or not name:
        return None
    rpc_id = message.get("id")
    # Never retain a payload-sized string or object as a correlation id.
    if type(rpc_id) not in (int, str) or (isinstance(rpc_id, str) and len(rpc_id) > 256):
        rpc_id = None
    return Observation.start(server, name, rpc_id, started, activation_ms)


def _classify(data, rpc_id):
    reply = _json(data)
    if (rpc_id is None or not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0"
            or type(reply.get("id")) is not type(rpc_id) or reply["id"] != rpc_id
            or "method" in reply):
        return None
    error = reply.get("error")
    if isinstance(error, dict) and "result" not in reply:
        code = error.get("code")
        if type(code) is int and isinstance(error.get("message"), str):
            return {-32800: "cancelled", -32001: "deadline"}.get(code, "protocol_error")
    result = reply.get("result")
    if not isinstance(result, dict) or "error" in reply:
        return None
    if result.get("resultType") == "input_required":
        return "input_required"
    task = result if result.get("resultType") == "task" else result.get("task")
    if isinstance(task, dict) and isinstance(task.get("taskId"), str):
        return "accepted"
    if result.get("resultType", "complete") != "complete":
        return None
    try:
        tool = CallToolResult.model_validate(result, strict=True)
    except (ValueError, RecursionError):
        return None
    return "tool_error" if tool.is_error else "complete"


class ReplyPrefix:
    """Decode at most 64 KiB. Preserve a partial SSE event across arbitrary chunks."""

    def __init__(self, headers):
        self.media = headers.get("content-type", "").partition(";")[0].strip().lower()
        self.remaining = MAX_RESPONSE_BYTES
        self.buffer = bytearray()
        self.after_cr = False
        if headers.get("content-encoding", "identity").lower() != "identity":
            self.remaining = 0

    def feed(self, chunk):
        if not self.remaining:
            return
        prefix = chunk[:self.remaining]
        self.remaining -= len(prefix)
        if self.media == "application/json":
            self.buffer.extend(prefix)
        elif self.media == "text/event-stream" and prefix:
            # Normalize SSE line endings, including a CRLF split between reads.
            if self.after_cr:
                prefix = prefix.removeprefix(b"\n")
            self.after_cr = prefix.endswith(b"\r")
            start = max(0, len(self.buffer) - 1)
            self.buffer.extend(prefix.replace(b"\r\n", b"\n").replace(b"\r", b"\n"))
            consumed = 0
            while (end := self.buffer.find(b"\n\n", start)) >= 0:
                lines = self.buffer[consumed:end].split(b"\n")
                kind = b"message"
                data = []
                for line in lines:
                    field, _, value = line.partition(b":")
                    if field == b"data":
                        data.append(value.removeprefix(b" "))
                    elif field == b"event":
                        kind = value.removeprefix(b" ")
                if data and kind in (b"message", b""):
                    yield b"\n".join(data)
                consumed = start = end + 2
            del self.buffer[:consumed]


class Observation:
    route = "direct"

    @classmethod
    def start(cls, server, name, rpc_id, started, activation_ms):
        if not _slots.acquire(blocking=False):
            store.drop_call(server, cls.route)
            return None
        tool = name if len(name) <= MAX_TOOL_NAME and name.isprintable() else store.OTHER_TOOLS
        return cls((server.id, server.owner_id, tool), rpc_id, started, activation_ms, server.owner_generation)

    def reply(self, category):
        self.finish(category, (time.monotonic() - self.started) * 1000)

    def __init__(self, key, rpc_id, started, activation_ms, owner_generation):
        self.owner_generation = owner_generation
        self.key = key
        self.rpc_id = rpc_id
        self.started = started
        self.activation_ms = activation_ms
        self.recorded = False

    def observe(self, data, status):
        try:
            category = _classify(data, self.rpc_id)
        except Exception:
            # A decoder failure is observation loss, never a response failure.
            self.finish("unknown")
            return
        if status >= 300 and category in ("complete", "accepted", "input_required"):
            return
        if category:
            self.reply(category)

    async def relay(self, upstream):
        decoder = ReplyPrefix(upstream.headers)
        try:
            async for chunk in upstream.aiter_raw():
                if decoder is not None:
                    try:
                        for event in decoder.feed(chunk):
                            self.observe(event, upstream.status_code)
                            if self.recorded:
                                break
                    except Exception:
                        # Accounting can't interrupt a response, even on an
                        # unexpected decoder or schema-validation error.
                        self.finish("unknown")
                    if self.recorded or not decoder.remaining:
                        decoder = None
                yield chunk
            if decoder and decoder.media == "application/json":
                self.observe(decoder.buffer, upstream.status_code)
            if upstream.status_code in (408, 504):
                self.finish("deadline")
            elif upstream.status_code >= 400:
                self.finish("transport_failure")
        except httpx.TransportError as exc:
            self.finish(dispatch_failure(exc))
            raise

    def finish(self, category="unknown", elapsed_ms=None):
        if not self.recorded:
            self.recorded = True
            _slots.release()
            store.record(
                self.key, category, elapsed_ms, self.activation_ms, route=self.route,
                rpc_id=self.rpc_id, owner_generation=self.owner_generation,
                observed_ms=(time.monotonic() - self.started) * 1000,
            )
