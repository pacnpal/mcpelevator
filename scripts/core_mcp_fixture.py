"""Synthetic core MCP and cost probes for qualify-two-labs.py."""

import asyncio
import base64
import hashlib
import json
import sys
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Literal

import httpx2
from fastmcp import Client, Context
from fastmcp.client.transports import StdioTransport, StreamableHttpTransport
from fastmcp.skills import Skill, SkillsClientExtension
from fastmcp.skills.provider import SkillCatalogProvider
from fastmcp.tools import ToolResult
from mcp.client.subscriptions import listen
from mcp.shared.exceptions import MCPError
from mcp.shared.subscriptions import ToolsListChanged
from mcp.types import ImageContent, PromptReference, ResourceLink, TextContent
from two_lab_fixture import publisher

POLICY = "org.example/review"
APPROVAL = "/api/settings/plugins/org.example/workspace/approval"
PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aFZ0AAAAASUVORK5CYII="
ERAS = {"legacy": "2025-11-25", "auto": "2026-07-28"}


def write_policy(data):
    path = data / "plugins/org.example/workspace.json"
    path.parent.mkdir(parents=True)
    manifest = json.dumps({
        "manifestVersion": 1, "hostApi": "^1.0.0",
        "id": "org.example", "name": "workspace", "version": "1.0.0",
        "requires": {}, "requests": [],
        "contributes": [{"id": "review", "point": "tool.policy@1", "deny": ["export_draft"]}],
    }).encode()
    path.write_bytes(manifest)
    return hashlib.sha256(manifest).hexdigest()


async def approve_policy(http, digest):
    (await http.put(APPROVAL, json={"digest": digest, "grants": []})).raise_for_status()


def lab_publisher(notebook):
    lab = notebook.parent.name
    server = publisher(notebook)
    server.instructions = f"Use only synthetic {lab} data."
    server.add_provider(SkillCatalogProvider({
        "procedures/field-check": Skill(
            name="field-check",
            description=f"{lab} nested review",
            instructions="Read [the guide](guides/units.txt). The procedure mentions export_draft.",
            files={"guides/units.txt": f"{lab} nested units\n"},
        ),
    }))

    @server.tool
    def lookup() -> str:
        """Get synthetic notebook availability in one ordinary call."""
        return f"{lab}: ready"

    @server.tool
    async def mixed(ctx: Context) -> ToolResult:
        await ctx.info("synthetic fixture log")
        await ctx.report_progress(1, 1)
        return ToolResult(
            content=[
                TextContent(type="text", text=f"{lab}: ready"),
                ImageContent(type="image", data=PIXEL, mime_type="image/png"),
            ],
            structured_content={"lab": lab, "ready": True},
        )

    @server.tool
    def export_draft() -> str:
        (notebook.parent / "export-called").touch()
        return f"{lab}: synthetic draft exported"

    @server.resource("probe://sample/status")
    def status_resource() -> str:
        return f"{lab}: ready"

    @server.resource("probe://sample/cell/{cell}")
    def cell_resource(cell: str) -> str:
        return f"{lab}: cell {cell}"

    @server.prompt
    def explain(cell: str) -> str:
        return f"Explain {lab} cell {cell}."

    @server.completion
    def complete(ref, argument, context):
        if isinstance(ref, PromptReference) and ref.name == "explain" and argument.name == "cell":
            return [cell for cell in ("A2", "B2") if cell.startswith(argument.value)]
        return None

    @server.tool
    def scaled_chart(detail: Literal["small", "large"]) -> ToolResult:
        return ToolResult(content=[
            TextContent(type="text", text=f"{lab}: 250 ms; cells A2/B2"),
            ResourceLink(type="resource_link", name="run chart",
                         uri=f"chart://series/{detail}", mime_type="image/svg+xml"),
        ])

    @server.resource("chart://series/{detail}", mime_type="image/svg+xml")
    def series(detail: str) -> str:
        points = {"small": 32, "large": 8192}[detail]
        with (notebook.parent / "chart-reads").open("a") as log:
            log.write(f"{detail}\n")
        coordinates = " ".join(f"{index},{(index * 37) % 100}" for index in range(points))
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {points} 100">'
                f'<title>{lab} synthetic run</title><polyline fill="none" stroke="black" '
                f'points="{coordinates}"/></svg>')

    return server


def client(target, mode="legacy", **kwargs):
    if isinstance(target, str):
        target = StreamableHttpTransport(
            target, httpx_client_factory=lambda **options: httpx2.AsyncClient(trust_env=False, **options),
        )
    extensions = [SkillsClientExtension()] if mode == "auto" else []
    return Client(target, mode=mode, extensions=extensions, timeout=12, **kwargs)


async def check_core(target, mode, prefix, *, upstream=False):
    logs = []
    progress = []

    async def on_log(message):
        if "synthetic fixture log" in str(message.data):
            logs.append(message.data)

    async def on_progress(value, total, message):
        progress.append((value, total))

    async with client(target, mode, log_handler=on_log) as connection:
        assert connection.protocol_version == ERAS[mode]
        found = await connection.call_tool(prefix + "mixed", {}, progress_handler=on_progress)
        text, image = found.content
        assert text.text == "north: ready" and image.mime_type == "image/png"
        assert base64.b64decode(image.data) == base64.b64decode(PIXEL)
        assert found.structured_content == {"lab": "north", "ready": True}
        assert progress == [(1, 1)]
        if upstream:
            assert len(logs) == 1
        resources = await connection.list_resources()
        templates = await connection.list_resource_templates()
        (uri,) = [str(item.uri) for item in resources
                  if str(item.uri).endswith("/status") and (not prefix or "north" in str(item.uri))]
        (template,) = [item.uri_template for item in templates
                       if item.uri_template.endswith("/cell/{cell}") and (not prefix or "north" in item.uri_template)]
        (literal,) = await connection.read_resource(uri)
        (cell,) = await connection.read_resource(template.replace("{cell}", "A2"))
        assert (literal.text, cell.text) == ("north: ready", "north: cell A2")
        assert any(item.name == prefix + "explain" for item in await connection.list_prompts())
        prompt = await connection.get_prompt(prefix + "explain", {"cell": "A2"})
        assert prompt.messages[0].content.text == "Explain north cell A2."
        capabilities = connection.server_capabilities
        try:
            result = await connection.session.complete(
                PromptReference(type="ref/prompt", name=prefix + "explain"),
                {"name": "cell", "value": "A"},
            )
        except MCPError as error:
            if upstream or error.error.code != -32601 or capabilities.completions is not None:
                raise
            completion = error.error.code
        else:
            assert result.completion.values == ["A2"]
            completion = result.completion.values
        return {
            "revision": connection.protocol_version,
            "capabilities": capabilities.model_dump(mode="json", exclude_none=True),
            "instructions": connection.instructions,
            "mixed_result": True, "progress_messages": len(progress), "log_messages": len(logs),
            "resource_and_template_reads": True, "prompt_list_and_get": True, "completion": completion,
        }


async def check_native(base):
    async with client(base + "/api/mcp") as connection:
        assert any(tool.name == "list_servers" for tool in await connection.list_tools())
        result = await connection.call_tool_mcp("list_servers", {})
        assert not result.is_error
        (resource,) = await connection.read_resource("mcpelevator://servers")
        names = ["mcpelevator", "north", "south"]
        assert all(name in resource.text and name in result.model_dump_json() for name in names)
        assert any(prompt.name == "diagnose_server" for prompt in await connection.list_prompts())
        prompt = await connection.get_prompt("diagnose_server", {"server_id": "synthetic"})
        assert "synthetic" in prompt.messages[0].content.text
        return {"revision": connection.protocol_version, "inventory": names, "diagnostic_prompt": True}


async def check_nested(base, route, labs):
    async with client(base + route, "auto") as connection:
        assert connection.protocol_version == ERAS["auto"]
        entries = [entry for entry in await connection.list_skills() if entry.frontmatter.name == "field-check"]
        assert len({entry.uri for entry in entries}) == len(entries) == len(labs)
        sizes = {}
        for entry in entries:
            lab = entry.frontmatter.description.split()[0]
            assert entry.uri.endswith("procedures/field-check/SKILL.md")
            fetched = await connection.get_skill(entry.uri)
            guide_uri = entry.uri.removesuffix("SKILL.md") + "guides/units.txt"
            (guide,) = [file for file in fetched.resources if file.uri == guide_uri]
            (root,) = await connection.read_resource(entry.uri)
            (resource,) = await connection.read_resource(guide.uri)
            assert "](guides/units.txt)" in root.text and "export_draft" in root.text
            data = resource.text.encode()
            assert data == f"{lab} nested units\n".encode()
            assert guide.size == len(data) and guide.digest == "sha256:" + hashlib.sha256(data).hexdigest()
            sizes[lab] = len(data)
        assert sorted(sizes) == sorted(labs)
        return sizes


async def check_policy(base, route, prefix, notebook):
    async with client(base + route) as connection:
        denied = prefix + "export_draft"
        assert not any(tool.name == denied for tool in await connection.list_tools())
        result = await connection.call_tool_mcp(denied, {})
        assert result.is_error and not (notebook.parent / "export-called").exists()
        allowed = await connection.call_tool(prefix + "lookup", {})
        assert allowed.content[0].text == "north: ready"


def result_bytes(result):
    return len(result.model_dump_json(by_alias=True, exclude_none=True).encode())


async def measure_costs(url):
    lookup_ms, comparison_ms = [], []
    lookup_bytes, comparison_bytes = [], []
    for sample in range(3):
        start = perf_counter()
        async with client(url) as connection:
            lookup = await connection.call_tool_mcp("north_lookup", {})
            assert lookup.content[0].text == "north: ready"
        lookup_ms.append(round((perf_counter() - start) * 1000, 3))
        lookup_bytes.append(result_bytes(lookup))

        start = perf_counter()
        jobs, sizes = {}, []
        async with client(url) as connection:
            for lab, units in (("north", "ms"), ("south", "s")):
                result = await connection.call_tool_mcp(
                    lab + "_compare", {"request_id": f"cost-{sample}", "units": units},
                )
                jobs[lab] = result.structured_content["job"]
                sizes.append(result_bytes(result))
        async with client(url) as connection:
            for lab, expected in (("north", (250, "ms")), ("south", (0.5, "s"))):
                result = await connection.call_tool_mcp(lab + "_status", {"job": jobs[lab]})
                data = result.structured_content
                assert data["job"] == jobs[lab] and data["cells"] == [f"{lab}-a", f"{lab}-b"]
                assert (data["delta"], data["units"]) == expected
                sizes.append(result_bytes(result))
        comparison_ms.append(round((perf_counter() - start) * 1000, 3))
        comparison_bytes.append(sum(sizes))

    return {
        "lookup": {"calls": 1, "polls": 0, "sessions": 1, "elapsed_ms": lookup_ms,
                   "median_ms": median(lookup_ms), "result_bytes": lookup_bytes},
        "comparison": {"calls": 4, "polls": 2, "sessions": 2, "elapsed_ms": comparison_ms,
                       "median_ms": median(comparison_ms), "result_bytes": comparison_bytes},
    }


async def measure_chart(url, notebook):
    log = notebook.parent / "chart-reads"
    async with client(url) as connection:
        results = [await connection.call_tool_mcp("north_scaled_chart", {"detail": detail})
                   for detail in ("small", "large")]
        assert not log.exists()
        initial, fetched = [], []
        for result in results:
            text, link = result.content
            assert text.text == "north: 250 ms; cells A2/B2" and isinstance(link, ResourceLink)
            initial.append(result_bytes(result))
            (svg,) = await connection.read_resource(link.uri)
            assert svg.mime_type == "image/svg+xml" and "<polyline" in svg.text
            fetched.append(len(svg.text.encode()))
    assert log.read_text().splitlines() == ["small", "large"]
    assert initial[0] == initial[1] and fetched[1] > 100 * fetched[0]
    return {"initial_result_bytes": initial, "svg_body_bytes": fetched,
            "reads_before_follow": 0, "reads_after_follow": 2}


async def qualify(base, http, group_api, group, north_id, notebooks, report):
    north = notebooks["north"]
    stdio = StdioTransport(command=sys.executable, args=[__file__, str(north)])
    report(operation="core", route="publisher stdio", **await check_core(stdio, "legacy", "", upstream=True))
    for route, prefix, labs in (
        ("/s/north/mcp", "", ["north"]), (group, "north_", ["north", "south"]),
    ):
        for mode in ERAS:
            report(operation="core", route=route, **await check_core(base + route, mode, prefix))
        guides = await check_nested(base, route, labs)
        report(operation="nested skill", route=route, revision=ERAS["auto"], guide_bytes=guides)
        await check_policy(base, route, prefix, north)
        report(operation="skill tool policy", route=route, revision=ERAS["legacy"],
               hidden=True, refused=True, north_dispatches=0)

    report(operation="native tools, resources and prompts", route="/api/mcp", **await check_native(base))
    async with client(base + group) as connection:
        result = await connection.call_tool("south_export_draft", {})
        assert result.content[0].text == "south: synthetic draft exported"
        assert (notebooks["south"].parent / "export-called").exists()
        assert not (north.parent / "export-called").exists()
    report(operation="unbound policy control", route=group, revision=ERAS["legacy"], south_dispatched=True)

    report(operation="lookup and comparison costs", route=group, revision=ERAS["legacy"],
           **await measure_costs(base + group))
    report(operation="deferred chart bytes", route=group, revision=ERAS["legacy"],
           **await measure_chart(base + group, north))
    async with client(base + group, "auto") as connection:
        async with listen(connection.session, tools_list_changed=True) as subscription:
            (await http.put(group_api, json={"members": [north_id]})).raise_for_status()
            event = await asyncio.wait_for(anext(aiter(subscription)), timeout=7)
        assert isinstance(event, ToolsListChanged)
    report(operation="group membership notification", route=group, revision=ERAS["auto"],
           notification=type(event).__name__)


if __name__ == "__main__":
    lab_publisher(Path(sys.argv[1])).run(transport="stdio", show_banner=False)
