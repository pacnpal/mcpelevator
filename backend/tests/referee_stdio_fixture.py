"""Two ordinary tool results used by the pinned MCP referee."""
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

server = FastMCP("referee-tool-fixture")


@server.tool
def test_simple_text() -> str:
    return "This is a simple text response for testing."


@server.tool
def test_error_handling() -> None:
    raise ToolError("This tool intentionally returns an error for testing")


if __name__ == "__main__":
    server.run()
