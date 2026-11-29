"""Serve a notebook preview to MCP clients."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.exceptions import NotFoundError, ToolError
from fastmcp.tools import ToolResult
from mcp.types import ResourceLink, TextContent

NOTEBOOK_MIME = "application/x-ipynb+json"
NATIVE = "notebook://workspace/source/{revision}"


def studio(notebook: Path, view: Path) -> FastMCP:
    server = FastMCP("Notebook Studio")
    view_uri = "ui://notebook-studio/preview-v1.html"

    @server.resource(view_uri, mime_type="text/html;profile=mcp-app")
    def preview_view() -> str:
        try:
            return view.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            raise NotFoundError("Preview view unavailable") from None

    @server.resource(NATIVE, mime_type=NOTEBOOK_MIME)
    def native_source(revision: str) -> bytes:
        try:
            original = notebook.read_bytes()
        except OSError:
            raise NotFoundError("Notebook revision unavailable") from None
        if sha256(original).hexdigest() != revision:
            raise NotFoundError("Notebook revision unavailable")
        return original

    @server.tool(meta={"ui": {"resourceUri": view_uri}})
    def preview_notebook(cell_id: str) -> ToolResult:
        """Preview a code cell from the notebook selected for this Server."""
        original = notebook.read_bytes()
        document = json.loads(original)
        for cell in document["cells"]:
            if cell.get("id") == cell_id and cell["cell_type"] == "code":
                source = cell["source"]
                revision = sha256(original).hexdigest()
                uri = NATIVE.format(revision=revision)
                return ToolResult(
                    content=[
                        TextContent(type="text", text=f"{notebook.name}, cell {cell_id}. Read the attached notebook source through this MCP endpoint."),
                        ResourceLink(
                            type="resource_link", uri=uri, name="Native notebook source",
                            mime_type=NOTEBOOK_MIME, size=len(original),
                            _meta={"mcpelevator.io/artifact": {
                                "kind": "source", "revision": revision, "versionedUri": uri,
                            }},
                        ),
                    ],
                    structured_content={"preview": {
                        "kind": "notebook", "title": notebook.name, "cell": cell_id,
                        "code": source if isinstance(source, str) else "".join(source),
                    }},
                )
        raise ToolError("Code cell unavailable")

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("notebook", type=Path)
    parser.add_argument("view", type=Path)
    args = parser.parse_args()
    studio(args.notebook, args.view).run(transport="stdio", show_banner=False)
