"""Serve one pinned document collection over stdio. Only the host supplies argv."""

import json
import sqlite3
import sys
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.tools import ToolResult
from mcp.types import ResourceLink, TextContent


def constant(text):
    def read() -> str:
        return text

    return read


def serve(database, server_id, revision, plugins=None):
    with sqlite3.connect(Path(database).as_uri() + "?mode=ro", uri=True) as db:
        row = db.execute(
            "SELECT plan, blueprint, pins FROM publishedrevision WHERE server_id = ? AND id = ?",
            (server_id, revision),
        ).fetchone()
    if row is None:
        raise ValueError("Published revision unavailable")
    plan = json.loads(row[0])
    mcp = FastMCP(plan["title"])
    pages = plan["publication"]["pages"]
    artifacts = plan["publication"].get("artifacts", {})

    def search(query: str) -> list[str]:
        """Find published pages containing the query. Read a result URI for the full text."""
        needle = query.casefold()
        return [
            uri
            for uri, body in pages.items()
            if needle in uri.casefold() or needle in body.casefold()
        ]

    def find_artifacts(query: str) -> ToolResult:
        """Find published passages by title, citation or resource URI."""
        needle = query.casefold()
        blocks = []
        for uri, artifact in artifacts.items():
            title = artifact["title"]
            citation = artifact["citation"]
            if not any(needle in value.casefold() for value in (uri, title, citation)):
                continue
            blocks.append(TextContent(type="text", text=f"{citation}\n{uri}"))
            blocks.append(
                ResourceLink(
                    type="resource_link",
                    uri=uri,
                    name=uri,
                    title=title,
                    description=citation,
                    mimeType="text/markdown",
                    _meta={
                        "mcpelevator.io/artifact": {"kind": artifact["kind"]},
                        "mcpelevator.io/publication-citation": True,
                    },
                )
            )
        return ToolResult(
            content=blocks or [TextContent(type="text", text="No matching passages.")]
        )

    tool = find_artifacts if artifacts else search
    if plan["publication"].get("workflow"):
        # Isolated interpreter: only add the installed backend containing this file.
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from app.plugins.workflow_runtime import workflow_tool

        tool = workflow_tool(
            database,
            Path(plugins),
            row[1],
            json.loads(row[2]),
            plan["publication"]["workflow"],
            server_id,
            revision,
        )
    for name in plan["tools"]:
        mcp.tool(tool, name=name)
    for uri, body in pages.items():
        artifact = artifacts.get(uri, {})
        mcp.resource(
            uri,
            name=uri,
            title=artifact.get("title"),
            description=artifact.get("citation"),
            mime_type="text/markdown",
        )(constant(body))
    for name, message in plan["publication"]["messages"].items():
        mcp.prompt(constant(message), name=name)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    serve(*sys.argv[1:])
