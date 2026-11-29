"""Contract checks for the independent two-lab publisher over real MCP stdio."""

import sys
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@pytest.fixture
async def lab(tmp_path):
    # The plain-tools contract works with an ordinary notebook file.
    notebook = tmp_path / "research.ipynb"
    notebook.write_text(
        '{"nbformat":4,"nbformat_minor":5,"metadata":{"lab":"North"},'
        '"cells":[{"cell_type":"markdown","id":"run-a","metadata":{},'
        '"source":"Run A: 450 ms"},{"cell_type":"markdown","id":"run-b","metadata":{},'
        '"source":"Run B: 0.2 s"}]}'
    )
    transport = StdioTransport(
        sys.executable, [str(SCRIPTS / "two_lab_fixture.py"), str(notebook)]
    )
    try:
        yield transport
    finally:
        await transport.disconnect()


async def test_plain_client_reopens_comparison_with_the_original_cell_citations(lab):
    async with Client(lab, mode="legacy") as client:
        receipt = await client.call_tool("compare", {"units": "ms", "request_id": "one"})

    async with Client(lab, mode="legacy") as reconnected:
        result = await reconnected.call_tool(
            "status", {"job": receipt.structured_content["job"]}
        )
        assert result.content[0].text == "North research.ipynb: run-a − run-b = 250 ms"
        assert result.structured_content["cells"] == ["run-a", "run-b"]


async def test_skills_client_reads_the_published_units_guide(lab):
    from fastmcp.skills import SkillsClientExtension

    async with Client(lab, extensions=[SkillsClientExtension()]) as client:
        entries = await client.list_skills()
        (review,) = [entry for entry in entries if entry.frontmatter.name == "review"]
        guide = next(file for file in review.resources if file.uri.endswith("/units.txt"))
        (content,) = await client.read_resource(guide.uri)
        assert content.text == "North reports comparisons in ms.\n"


async def test_status_advertises_a_standard_mcp_app_resource(lab):
    async with Client(lab, mode="legacy") as client:
        status = next(tool for tool in await client.list_tools() if tool.name == "status")
        assert status.meta and "ui" in status.meta
        (chart,) = await client.read_resource(status.meta["ui"]["resourceUri"])
        assert chart.mime_type == "text/html;profile=mcp-app"


async def test_headless_client_can_read_the_comparisons_cited_chart_data(lab):
    from mcp.types import ResourceLink

    async with Client(lab, mode="legacy") as client:
        receipt = await client.call_tool("compare", {"units": "ms", "request_id": "csv"})
        result = await client.call_tool("status", {"job": receipt.structured_content["job"]})
        (link,) = [block for block in result.content if isinstance(block, ResourceLink)]
        (data,) = await client.read_resource(link.uri)
        assert data.text == "cell,value,units\nrun-a,450,ms\nrun-b,200,ms\n"


async def test_plain_tools_offer_the_units_choice_without_an_elicitation_handler(lab):
    async with Client(lab, mode="legacy") as client:
        reply = await client.call_tool("compare", {"request_id": "choose"})
        assert reply.structured_content == {"required": "units", "choices": ["ms", "s"]}


async def test_reconnected_client_recovers_same_job_after_publisher_process_changes(lab):
    async with Client(lab, mode="legacy") as client:
        args = {"units": "ms", "request_id": "same-run"}
        receipt = await client.call_tool("compare", args)
    await lab.disconnect()

    async with Client(lab, mode="legacy") as client:
        replay = await client.call_tool("compare", args)
        assert replay.structured_content == receipt.structured_content
