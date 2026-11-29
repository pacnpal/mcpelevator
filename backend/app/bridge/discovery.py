"""MCP tool discovery that requires a terminal page."""

from fastmcp import Client
from fastmcp.client.mixins.tools import AUTO_PAGINATION_MAX_PAGES
from mcp import MCPError, types
from mcp.client.caching import CacheMode


_INCOMPLETE = "io.mcpelevator/incomplete-tool-list"


def incomplete_listing(error: MCPError) -> bool:
    return error.data == _INCOMPLETE


async def complete_tools(
    client: Client, max_pages: int = AUTO_PAGINATION_MAX_PAGES, *, cache_mode: CacheMode = "use",
) -> list[types.Tool]:
    tools = []
    cursor = None
    seen = set()
    for _ in range(max_pages):
        try:
            page = await client.list_tools_mcp(cursor=cursor, cache_mode=cache_mode)
        except MCPError as exc:
            if cursor is None:
                raise
            raise _incomplete_error() from exc
        tools.extend(page.tools)
        cursor = page.next_cursor
        if cursor is None:
            return tools
        if cursor in seen:
            break
        seen.add(cursor)
    raise _incomplete_error()


def _incomplete_error() -> MCPError:
    return MCPError(
        code=types.INTERNAL_ERROR, message="Tool discovery did not reach a final page", data=_INCOMPLETE,
    )
