"""Observe a typed SDK tool dispatch to a particular bridge."""

import asyncio
import time

import httpx2
from mcp import types
from mcp.shared.exceptions import MCPError

from app.outcomes import store
from app.usage.attribution import MAX_TOOL_NAME


async def observe(
    server_id, owner_id, tool, route, call, *, owner_generation, deadline: asyncio.Timeout | None = None,
):
    started = time.monotonic()
    name = tool if len(tool) <= MAX_TOOL_NAME and tool.isprintable() else store.OTHER_TOOLS
    category = "unknown"
    elapsed = None
    try:
        result = await call
        if isinstance(result, types.InputRequiredResult):
            category = "input_required"
        elif getattr(result, "is_error", None) is not None:
            category = "tool_error" if result.is_error else "complete"
            elapsed = (time.monotonic() - started) * 1000
        elif getattr(result, "task_id", None) is not None:
            category = "accepted"
        return result
    except MCPError as exc:
        if exc.code == types.REQUEST_TIMEOUT:
            category = "deadline"
        elif exc.code == types.CONNECTION_CLOSED:
            category = "transport_failure"
        else:
            category = "cancelled" if exc.code == -32800 else "protocol_error"
            elapsed = (time.monotonic() - started) * 1000
        raise
    except asyncio.CancelledError:
        # An enclosing timeout translates its cancellation only after we unwind.
        if deadline is not None and deadline.expired():
            category = "deadline"
        raise
    except (TimeoutError, httpx2.TimeoutException):
        category = "deadline"
        raise
    except (httpx2.HTTPError, OSError):
        category = "transport_failure"
        raise
    finally:
        store.record(
            (server_id, owner_id, name), category, elapsed, route=route,
            owner_generation=owner_generation, observed_ms=(time.monotonic() - started) * 1000,
        )
