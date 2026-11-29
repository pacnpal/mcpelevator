"""Exercise the artifact examples on a disposable, loopback-only gateway."""

import argparse
import asyncio
import json
import os
import sqlite3
import sys
from base64 import b64decode
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from fastmcp import Client
from mcp.shared.exceptions import MCPError
from mcp.types import ResourceLink

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "backend/sdk/examples"
VIEW = EXAMPLES / "artifact-view/dist/view.html"
NOTEBOOK = EXAMPLES / "notebook-studio/water.ipynb"
MAP = EXAMPLES / "map-studio"
GROUP = "artifacts"
CASES = (
    ("Notebook", "preview_notebook", {"cell_id": "estimate"}, "application/x-ipynb+json"),
    ("Map", "preview_map", {}, "application/geo+json"),
)


def focus(workspace, layer):
    with sqlite3.connect(workspace) as desktop:
        desktop.execute("UPDATE desktop SET selected = ?", (layer,))


async def api(control, method, path, **kwargs):
    reply = await control.request(method, "/api" + path, **kwargs)
    return reply.raise_for_status().json()


async def wait_for_gateway(control, gateway):
    async with asyncio.timeout(30):
        while gateway.returncode is None:
            try:
                if (await control.get("/api/health")).is_success:
                    return
            except httpx.ConnectError:
                pass
            await asyncio.sleep(0.1)
    raise RuntimeError(f"Gateway exited with {gateway.returncode}")


async def provision(control, workspace):
    await api(control, "PATCH", "/settings", json={"default_auth_provider": "bearer"})
    servers = {}
    for name, script, source in (
        ("Notebook", EXAMPLES / "notebook-studio/preview_server.py", NOTEBOOK),
        ("Map", MAP / "server.py", workspace),
    ):
        row = await api(control, "POST", "/servers", json={
            "name": name, "enabled": True, "idle_timeout_s": 0,
            "runner": "command", "command": sys.executable,
            "args": list(map(str, [script, source, VIEW])),
        })
        servers[name] = row
    async with asyncio.timeout(45):
        for row in servers.values():
            while True:
                detail = await api(control, "GET", "/servers/" + row["id"])
                if detail["state"] == "running":
                    break
                assert detail["state"] != "failed", detail.get("last_error")
                await asyncio.sleep(0.2)
    group = await api(control, "PUT", f"/groups/{GROUP}", json={
        "members": [row["id"] for row in servers.values()],
    })
    return servers, group["url"]


async def scoped_token(control, scope):
    record = await api(control, "POST", "/tokens", json={"name": "qualification", "scope": scope})
    return record["token"]


async def inspect_preview(client, tool_name, arguments, expected_mime):
    tools = {tool.name: tool for tool in await client.list_tools()}
    view_uri = tools[tool_name].meta["ui"]["resourceUri"]
    (view,) = await client.read_resource(view_uri)
    assert view.mime_type == "text/html;profile=mcp-app" and view.text == VIEW.read_text()
    result = await client.call_tool(tool_name, arguments)
    (source,) = [item for item in result.content if isinstance(item, ResourceLink)]
    (native,) = await client.read_resource(source.uri)
    assert source.meta["mcpelevator.io/artifact"]["kind"] == "source"
    assert native.mime_type == expected_mime
    preview = result.structured_content["preview"]
    if preview["kind"] == "notebook":
        assert preview["code"] == "water_level = 2.4\n"
        assert b64decode(native.blob) == NOTEBOOK.read_bytes()
    else:
        assert preview["title"] == "Harbor markers"
        assert json.loads(native.text)["features"][0]["geometry"]["coordinates"] == [-122.4, 37.8]
    print(json.dumps({"tool": tool_name, "protocol": client.protocol_version,
                      "preview": preview["kind"], "native_mime": native.mime_type}), flush=True)
    return source.uri, preview


async def qualify(control, workspace, servers, group_url):
    group_token = await scoped_token(control, f"group:{GROUP}")
    direct_tokens = {}
    direct_sources = {}
    async with Client(group_url, auth=group_token, mode="legacy") as grouped:
        for name, tool, args, mime in CASES:
            server = servers[name]
            direct_tokens[name] = await scoped_token(control, server["id"])
            direct_url = server["urls"]["mcp"]
            async with Client(direct_url, auth=direct_tokens[name], mode="legacy") as direct:
                direct_uri, direct_preview = await inspect_preview(direct, tool, args, mime)
            direct_sources[name] = direct_uri
            grouped_tool = f'{server["slug"]}_{tool}'
            group_uri, group_preview = await inspect_preview(grouped, grouped_tool, args, mime)
            assert direct_preview == group_preview and direct_uri != group_uri
            second = await scoped_token(control, f"group:{GROUP}")
            async with Client(group_url, auth=second, mode="legacy") as other:
                try:
                    await other.read_resource(group_uri)
                except MCPError as error:
                    assert any(word in str(error).lower() for word in ("not found", "unavailable"))
                else:
                    raise AssertionError("A different token reopened the issued group locator")
            # Playground issues a scoped handle for the same native source.
            server_path = "/servers/" + server["id"]
            called = await api(control, "POST", f"{server_path}/tools/{tool}/call",
                               json={"arguments": args})
            (block,) = [item for item in called["content"] if item["type"] == "resource_link"]
            artifact = block["artifact"]
            assert artifact["kind"] == "source" and artifact["uri"] == str(direct_uri)
            read = await api(control, "POST", f"{server_path}/library/read",
                             json={"handle": artifact["handle"]})
            assert read["contents"][0]["mime_type"] == mime
            print(json.dumps({"case": name, "group_locator_rejected_for_second_token": True,
                              "playground_handle_read": True}), flush=True)

        slug = servers["Map"]["slug"]
        focus(workspace, "upland")
        denied = await grouped.call_tool(f"{slug}_rename_layer", {
            "layer": "harbor", "expected_revision": 7, "title": "Wrong target",
        })
        assert denied.structured_content["status"] == "conflict"
        upland = (await grouped.call_tool(f"{slug}_preview_map", {})).structured_content["preview"]
        focus(workspace, "harbor")
        harbor = (await grouped.call_tool(f"{slug}_preview_map", {})).structured_content["preview"]
        assert (upland["title"], upland["revision"]) == ("Upland checkpoints", 7)
        assert (harbor["title"], harbor["revision"]) == ("Harbor markers", 7)
        print(json.dumps({"group_stale_selection": "conflict", "both_layer_revisions": 7}), flush=True)

    denied = await control.post(servers["Notebook"]["urls"]["mcp"], headers={
        "Authorization": "Bearer " + direct_tokens["Map"],
    }, json={"jsonrpc": "2.0", "id": 1, "method": "resources/read",
             "params": {"uri": str(direct_sources["Notebook"])}})
    assert denied.status_code in {401, 403}
    print(json.dumps({"wrong_direct_server_token": denied.status_code}), flush=True)


async def run(port, hold):
    if not VIEW.is_file():
        raise SystemExit("Build the TypeScript App in backend/sdk/examples/artifact-view first")
    with TemporaryDirectory(prefix="mcpe-artifacts-") as data:
        workspace = Path(data) / "map.sqlite"
        with sqlite3.connect(workspace) as desktop:
            desktop.executescript((MAP / "workspace.sql").read_text())
        gateway = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
            "--port", str(port), "--log-level", "warning", cwd=ROOT / "backend",
            env={**os.environ, "MCPE_DATA_DIR": data, "MCPE_CONTROL_MCP": "false",
                 "MCPE_CATALOG_MIRROR": "false"},
        )
        try:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as control:
                await wait_for_gateway(control, gateway)
                servers, group_url = await provision(control, workspace)
                await qualify(control, workspace, servers, group_url)
                if hold:
                    # Only the synthetic, loopback-only fixture is opened for browser deep links.
                    await api(control, "PATCH", "/settings", json={"default_auth_provider": "none"})
                    print(json.dumps({
                        "inspector_ready": True,
                        "direct": {name: row["urls"]["mcp"] for name, row in servers.items()},
                        "group": group_url,
                        "tools": {name: f'{servers[name]["slug"]}_{tool}' for name, tool, _, _ in CASES},
                    }), flush=True)
                    await asyncio.Event().wait()
        finally:
            if gateway.returncode is None:
                gateway.terminate()
                await gateway.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8369)
    parser.add_argument("--hold", action="store_true", help="Keep the synthetic gateway open for Inspector")
    args = parser.parse_args()
    asyncio.run(run(args.port, args.hold))
