"""Serve one pinned document collection over stdio. Only the host supplies argv."""

import json
import sqlite3
import sys
from pathlib import Path

from fastmcp import FastMCP


def constant(text):
    def read() -> str:
        return text

    return read


def serve(database, server_id, revision):
    with sqlite3.connect(Path(database).as_uri() + "?mode=ro", uri=True) as db:
        row = db.execute(
            "SELECT plan FROM publishedrevision WHERE server_id = ? AND id = ?",
            (server_id, revision),
        ).fetchone()
    if row is None:
        raise ValueError("Published revision unavailable")
    plan = json.loads(row[0])
    mcp = FastMCP(plan["title"])
    pages = plan["publication"]["pages"]

    def search(query: str) -> list[str]:
        """Find published pages containing the query. Read a result URI for the full text."""
        needle = query.casefold()
        return [
            uri
            for uri, body in pages.items()
            if needle in uri.casefold() or needle in body.casefold()
        ]

    for name in plan["tools"]:
        mcp.tool(search, name=name)
    for uri, body in pages.items():
        mcp.resource(uri, name=uri, mime_type="text/markdown")(constant(body))
    for name, message in plan["publication"]["messages"].items():
        mcp.prompt(constant(message), name=name)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    serve(*sys.argv[1:])
