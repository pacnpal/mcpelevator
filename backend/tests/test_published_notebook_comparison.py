"""Compare a notebook through the published Procedure's public tool."""

import json

import pytest
import test_playground_procedure as procedure
import test_workflow_builder as workflows

projects = workflows.projects
mount = workflows.mount
gateway = workflows.gateway
installed = procedure.installed
owners = procedure.owners


@pytest.fixture
def lab_pack(gateway, mount, installed):
    mount("lab-runs", "typescript")
    workflows.approval(gateway, "lab-runs").raise_for_status()


def seed_notebook(tmp_path, target):
    path = tmp_path / "workspaces" / procedure.PROVIDER / target / "0" / "research.ipynb"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "nbformat": 4,
        "metadata": {"lab": "North"},
        "cells": [
            {"id": "north-a", "cell_type": "markdown", "source": "Run A: 450 ms"},
            {"id": "north-b", "cell_type": "markdown", "source": "Run B: 0.2 s"},
        ],
    }))
    return path


def publish(gateway, target, step="org.lab/compare-ms", *, headers=None):
    plan = gateway.post(
        procedure.API + "/preview",
        headers=headers,
        json={
            "target": target,
            "input": {
                "title": "North Procedure",
                "steps": [{"step": "org.words/format"}],
                "comparison": [{
                    "notebook": "research.ipynb",
                    "first_cell": "north-a",
                    "second_cell": "north-b",
                    "step": step,
                }],
            },
        },
    )
    assert plan.status_code == 200, plan.text
    server = procedure.commit(gateway, plan.json(), headers)
    return gateway.get(
        "/api/servers/" + server["id"], headers=headers
    ).raise_for_status().json()


async def test_published_procedure_compares_its_bound_notebook(gateway, lab_pack, tmp_path):
    target = procedure.project(gateway)
    seed_notebook(tmp_path, target)
    async with workflows.stock_session(publish(gateway, target)) as client:
        result = await client.call_tool("compare_runs", {"units": "ms"})
    assert not result.is_error, result.content
    assert result.content[0].text == "North research.ipynb: north-a − north-b = 250 ms"


async def test_source_citation_reopens_only_the_issued_notebook_revision(
    gateway, lab_pack, tmp_path
):
    from hashlib import sha256

    from mcp.shared.exceptions import MCPError

    target = procedure.project(gateway)
    path = seed_notebook(tmp_path, target)
    original = path.read_bytes()
    notebook = json.loads(original)
    notebook["cells"].append(
        {"id": "private", "cell_type": "markdown", "source": "Unrelated workspace content"}
    )
    path.write_text(json.dumps(notebook))
    revision = sha256(path.read_bytes()).hexdigest()
    async with workflows.stock_session(publish(gateway, target)) as client:
        result = await client.call_tool("compare_runs", {"units": "ms"})
        assert result.structured_content["revision"] == revision
        (link,) = [item for item in result.content if getattr(item, "mime_type", None) == "application/json"]
        (resource,) = (await client.read_resource(link.uri)).contents
        assert json.loads(resource.text) == {
            "notebook": "research.ipynb",
            "revision": revision,
            "cells": [
                {"id": "north-a", "source": "Run A: 450 ms"},
                {"id": "north-b", "source": "Run B: 0.2 s"},
            ],
        }
        path.write_bytes(original.replace(b"450 ms", b"550 ms"))
        with pytest.raises(MCPError, match="Notebook revision unavailable"):
            await client.read_resource(link.uri)
        updated = await client.call_tool("compare_runs", {"units": "ms"})
        assert updated.content[0].text == "North research.ipynb: north-a − north-b = 350 ms"


async def test_published_comparison_advertises_its_chart_and_csv(
    gateway, lab_pack, tmp_path
):
    target = procedure.project(gateway)
    seed_notebook(tmp_path, target)
    async with workflows.stock_session(publish(gateway, target)) as client:
        tool = next(tool for tool in (await client.list_tools()).tools if tool.name == "compare_runs")
        assert tool.meta and "ui" in tool.meta
        (chart,) = (await client.read_resource(tool.meta["ui"]["resourceUri"])).contents
        assert chart.mime_type == "text/html;profile=mcp-app"
        assert 'data-lab="North"' in chart.text and 'id="citation"' in chart.text
        result = await client.call_tool(tool.name, {"units": "ms"})
        (link,) = [item for item in result.content if getattr(item, "mime_type", None) == "text/csv"]
        (csv,) = (await client.read_resource(link.uri)).contents
        assert csv.text == "cell,value,units\nnorth-a,450,ms\nnorth-b,200,ms\n"


async def test_published_comparison_runs_the_selected_lab_workflow(gateway, lab_pack, tmp_path):
    target = procedure.project(gateway)
    seed_notebook(tmp_path, target)
    async with workflows.stock_session(publish(gateway, target, "org.lab/compare-s")) as client:
        result = await client.call_tool("compare_runs", {"units": "ms"})
    assert result.structured_content["units"] == "s"
    assert result.structured_content["delta"] == 0.25


async def test_lab_skill_guides_tool_selection_and_flags_wrong_units(gateway, lab_pack, tmp_path):
    from test_publication_skills import reader

    target = procedure.project(gateway)
    seed_notebook(tmp_path, target)
    server = publish(gateway, target)
    async with reader({"id": server["id"], "revision": server["command"]}, skills=True) as client:
        entries = await client.list_skills()
        guide = next((entry for entry in entries if entry.frontmatter.name == "run-comparison"), None)
        assert guide is not None, "The approved lab comparison Skill is missing"
        (body,) = await client.read_resource(guide.uri)
        assert "Read units.txt" in body.text
        assert "compare_runs" in body.text
        guide_file = next(file for file in guide.resources if file.uri.endswith("/units.txt"))
        (units,) = await client.read_resource(guide_file.uri)
        assert units.text == "Report comparisons in ms.\n"


async def test_published_units_answer_is_bound_to_the_asked_revision(gateway, lab_pack, tmp_path):
    target = procedure.project(gateway)
    path = seed_notebook(tmp_path, target)
    async with workflows.stock_session(publish(gateway, target)) as client:
        question = await client.call_tool("compare_runs", {})
        assert question.content[0].text == "North research.ipynb: choose units (ms or s)."
        answer = {"units": "ms", "answer_for": question.structured_content["answer_for"]}
        result = await client.call_tool("compare_runs", answer)
        assert result.structured_content["requested_units"] == "ms"
        assert result.content[0].text == "North research.ipynb: north-a − north-b = 250 ms"
        path.write_bytes(path.read_bytes().replace(b"450 ms", b"550 ms"))
        stale = await client.call_tool("compare_runs", answer)
        assert stale.is_error
        assert stale.content[0].text == "Notebook comparison question changed"


async def test_published_comparison_asks_an_elicitation_capable_client(gateway, lab_pack, tmp_path):
    from app.db.models import Server
    from app.runners import build_spec
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    target = procedure.project(gateway)
    seed_notebook(tmp_path, target)
    spec = build_spec(Server(**publish(gateway, target)))
    observed = []

    async def answer(message, *_):
        observed.append(message)
        return {"units": "ms"}

    transport = StdioTransport(command=spec.command, args=spec.args)
    async with Client(transport, mode="legacy", elicitation_handler=answer) as client:
        result = await client.call_tool("compare_runs", {})
    assert observed == ["North research.ipynb: choose units (ms or s)."]
    assert result.structured_content["requested_units"] == "ms"
    assert result.content[0].text == "North research.ipynb: north-a − north-b = 250 ms"


async def test_workspace_transfer_invalidates_an_existing_publication_citation(
    gateway, lab_pack, owners, tmp_path
):
    from conftest import mint_token
    from mcp.shared.exceptions import MCPError

    ada, bea = owners
    target = procedure.project(gateway, ada)
    procedure.project(gateway, bea)
    seed_notebook(tmp_path, target)
    server = publish(gateway, target, headers=ada)
    admin = {"Authorization": "Bearer " + mint_token("control")}
    users = gateway.get("/api/users", headers=admin).raise_for_status().json()
    next_owner = next(user["id"] for user in users if user["name"] == "Bea")
    async with workflows.stock_session(server) as client:
        result = await client.call_tool("compare_runs", {"units": "ms"})
        (link,) = [item for item in result.content if getattr(item, "mime_type", None) == "application/json"]
        gateway.patch(
            "/api/servers/" + target, headers=admin, json={"owner_id": next_owner}
        ).raise_for_status()
        with pytest.raises(MCPError, match="Notebook workspace binding changed"):
            await client.read_resource(link.uri)


async def test_published_csv_preserves_distinct_run_durations(gateway, lab_pack, tmp_path):
    target = procedure.project(gateway)
    path = seed_notebook(tmp_path, target)
    path.write_bytes(
        path.read_bytes().replace(b"450 ms", b"1234567 ms").replace(b"0.2 s", b"1234566 ms")
    )
    async with workflows.stock_session(publish(gateway, target)) as client:
        result = await client.call_tool("compare_runs", {"units": "ms"})
        assert result.structured_content["runs"] == [1234567, 1234566]
        assert result.structured_content["delta"] == 1
        (link,) = [item for item in result.content if getattr(item, "mime_type", None) == "text/csv"]
        (csv,) = (await client.read_resource(link.uri)).contents
    assert csv.text == "cell,value,units\nnorth-a,1234567,ms\nnorth-b,1234566,ms\n"
