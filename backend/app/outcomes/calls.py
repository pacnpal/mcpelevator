"""Observe a typed SDK tool dispatch to a particular bridge."""

import time

from mcp import types
from mcp.shared.exceptions import MCPError

from app.outcomes import store
from app.usage.attribution import MAX_TOOL_NAME


async def observe(server_id, owner_id, tool, route, call):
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
    except TimeoutError:
        category = "deadline"
        raise
    finally:
        store.record((server_id, owner_id, name), category, elapsed, route=route)
