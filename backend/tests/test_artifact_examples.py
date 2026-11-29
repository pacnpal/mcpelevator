"""Call the independently launched artifact examples over ordinary MCP stdio."""

import json
import sqlite3
import subprocess
import sys
from base64 import b64decode
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from mcp.shared.exceptions import MCPError
from mcp.types import ResourceLink

EXAMPLES = Path(__file__).resolve().parents[1] / "sdk" / "examples"
MAP = EXAMPLES / "map-studio"
VIEW = EXAMPLES / "artifact-view" / "dist" / "view.html"
HOST = Path(__file__).with_name("artifact_view_host.mjs")


def stdio(script, *args):
    return Client(
        StdioTransport(command=sys.executable, args=[str(script), *map(str, args)]),
        mode="legacy",
    )


@pytest.fixture
def notebook(tmp_path):
    path = tmp_path / "water.ipynb"
    path.write_bytes((EXAMPLES / "notebook-studio" / "water.ipynb").read_bytes())
    return path


async def test_python_notebook_publishes_typed_cell_preview(notebook):
    async with stdio(EXAMPLES / "notebook-studio" / "preview_server.py", notebook, VIEW) as client:
        result = await client.call_tool("preview_notebook", {"cell_id": "estimate"})
    assert result.structured_content == {
        "preview": {
            "kind": "notebook",
            "title": "water.ipynb",
            "cell": "estimate",
            "code": "water_level = 2.4\n",
        },
    }


@pytest.fixture
def app_view():
    if not VIEW.is_file():
        pytest.skip("Build sdk/examples/artifact-view to run rendered App checks")
    return VIEW


async def render_app(client, name, arguments, *, read_native=False, preview_kind=None):
    tools = {tool.name: tool for tool in await client.list_tools()}
    tool = tools[name]
    (view,) = await client.read_resource(tool.meta["ui"]["resourceUri"])
    assert view.mime_type == "text/html;profile=mcp-app"
    result = await client.session.call_tool(name, arguments)
    payload = {
        "html": view.text, "arguments": arguments,
        "result": result.model_dump(mode="json", by_alias=True, exclude_none=True),
    }
    if preview_kind is not None:
        payload["result"]["structuredContent"]["preview"]["kind"] = preview_kind
    if read_native:
        (source,) = [block for block in result.content if isinstance(block, ResourceLink)]
        native = await client.session.read_resource(source.uri)
        payload["native"] = native.model_dump(mode="json", by_alias=True, exclude_none=True)
    host = subprocess.run(
        ["node", HOST], input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert host.returncode == 0, host.stderr
    return json.loads(host.stdout)


async def test_typescript_app_renders_the_python_notebook_preview(notebook, app_view):
    async with stdio(EXAMPLES / "notebook-studio" / "preview_server.py", notebook, app_view) as client:
        preview = await render_app(client, "preview_notebook", {"cell_id": "estimate"})
    assert preview == {
        "title": "water.ipynb",
        "caption": "Cell estimate",
        "code": "water_level = 2.4\n",
    }


@pytest.fixture
def map_workspace(tmp_path):
    path = tmp_path / "map.sqlite"
    with sqlite3.connect(path) as editor:
        editor.executescript((MAP / "workspace.sql").read_text())
    return path


async def test_typescript_app_renders_the_second_packages_map(map_workspace, app_view):
    async with stdio(MAP / "server.py", map_workspace, app_view) as client:
        preview = await render_app(client, "preview_map", {})
    assert preview == {
        "title": "Harbor markers",
        "caption": "Layer harbor · Revision 7",
        "code": None,
        "points": ["Pier", "Buoy"],
        "selected": "Pier (37.8°, -122.4°)",
    }


async def test_current_map_selection_can_be_renamed(map_workspace):
    async with stdio(MAP / "server.py", map_workspace, VIEW) as client:
        shown = (await client.call_tool("preview_map", {})).structured_content["preview"]
        changed = await client.call_tool("rename_layer", {
            "layer": shown["layer"], "expected_revision": shown["revision"],
            "title": "Survey markers",
        })
        reopened = (await client.call_tool("preview_map", {})).structured_content["preview"]
    assert changed.structured_content == {"status": "applied", "revision": 8}
    assert (reopened["title"], reopened["revision"]) == ("Survey markers", 8)


async def test_stale_selection_does_not_rename_either_layer(map_workspace):
    async with stdio(MAP / "server.py", map_workspace, VIEW) as client:
        selected = (await client.call_tool("preview_map", {})).structured_content["preview"]
        with sqlite3.connect(map_workspace) as editor:
            editor.execute("UPDATE desktop SET selected = 'upland'")
        reply = await client.call_tool("rename_layer", {
            "layer": selected["layer"], "expected_revision": selected["revision"],
            "title": "Wrong target",
        })
        upland = (await client.call_tool("preview_map", {})).structured_content["preview"]
        with sqlite3.connect(map_workspace) as editor:
            editor.execute("UPDATE desktop SET selected = 'harbor'")
        harbor = (await client.call_tool("preview_map", {})).structured_content["preview"]
    assert reply.structured_content["status"] == "conflict"
    assert (upland["title"], upland["revision"]) == ("Upland checkpoints", 7)
    assert (harbor["title"], harbor["revision"]) == ("Harbor markers", 7)


async def test_headless_notebook_client_can_read_exact_native_bytes(notebook):
    async with stdio(EXAMPLES / "notebook-studio" / "preview_server.py", notebook, VIEW) as client:
        result = await client.call_tool("preview_notebook", {"cell_id": "estimate"})
        links = [block for block in result.content if isinstance(block, ResourceLink)]
        assert len(links) == 1, "Preview omitted the native notebook locator"
        (source,) = links
        (body,) = await client.read_resource(source.uri)
        assert source.meta["mcpelevator.io/artifact"]["kind"] == "source"
        assert (body.mime_type, b64decode(body.blob)) == (
            "application/x-ipynb+json", notebook.read_bytes()
        )
        notebook.write_bytes(notebook.read_bytes() + b"\n")
        with pytest.raises(MCPError, match="revision unavailable"):
            await client.read_resource(source.uri)


async def test_headless_map_client_reopens_the_original_layer_after_focus_changes(map_workspace):
    async with stdio(MAP / "server.py", map_workspace, VIEW) as client:
        result = await client.call_tool("preview_map", {})
        links = [block for block in result.content if isinstance(block, ResourceLink)]
        assert len(links) == 1, "Preview omitted the native map locator"
        (source,) = links
        assert source.meta["mcpelevator.io/artifact"]["kind"] == "source"
        with sqlite3.connect(map_workspace) as editor:
            editor.execute("UPDATE desktop SET selected = 'upland'")
        (body,) = await client.read_resource(source.uri)
        native = json.loads(body.text)
    assert (body.mime_type, native["name"], native["features"][0]["geometry"]) == (
        "application/geo+json", "Harbor markers",
        {"type": "Point", "coordinates": [-122.4, 37.8]},
    )


async def test_app_retrieves_native_source_only_on_request(notebook, app_view):
    async with stdio(EXAMPLES / "notebook-studio" / "preview_server.py", notebook, app_view) as client:
        view = await render_app(client, "preview_notebook", {"cell_id": "estimate"}, read_native=True)
    assert (view["derived"], view["source"], view["before_click"]) == (
        "Derived preview", "Native source", [],
    )
    assert len(view["reads"]) == 1
    assert view["reads"][0].startswith("notebook://workspace/source/")
    assert view["native"] == notebook.read_text(encoding="utf-8")


async def test_unknown_preview_leaves_the_native_source_usable(map_workspace, app_view):
    async with stdio(MAP / "server.py", map_workspace, app_view) as client:
        view = await render_app(
            client, "preview_map", {}, read_native=True, preview_kind="future-map",
        )
    assert view["title"] is None
    assert view["source"] == "Native source"
    assert json.loads(view["native"])["name"] == "Harbor markers"


@pytest.mark.parametrize(
    ("entry", "tool_name", "arguments"),
    [
        ("notebook", "preview_notebook", {"cell_id": "estimate"}),
        ("map", "preview_map", {}),
    ],
)
async def test_missing_app_keeps_the_plain_result_and_locator(
    notebook, map_workspace, entry, tool_name, arguments
):
    script, source = (
        (EXAMPLES / "notebook-studio" / "preview_server.py", notebook)
        if entry == "notebook"
        else (MAP / "server.py", map_workspace)
    )
    async with stdio(script, source, source.with_suffix(".missing.html")) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        with pytest.raises(MCPError, match="Preview view unavailable"):
            await client.read_resource(tools[tool_name].meta["ui"]["resourceUri"])
        result = await client.call_tool(tool_name, arguments)
        assert result.content[0].type == "text"
        (native,) = await client.read_resource(result.content[1].uri)
        assert native.mime_type in {"application/x-ipynb+json", "application/geo+json"}
