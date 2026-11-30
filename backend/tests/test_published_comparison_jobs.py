"""Stock clients of a published notebook comparison."""

import asyncio
from contextlib import asynccontextmanager

import pytest
from test_published_notebook_comparison import (
    gateway,
    installed,
    lab_pack,
    mount,
    owners,
    projects,
    publish,
    seed_notebook,
)
from test_playground_procedure import project
from test_workflow_builder import stock_session
from test_notebook_tasks import tasks_sdk


@pytest.fixture
def published_lab(gateway, lab_pack, tmp_path):
    target = project(gateway)
    seed_notebook(tmp_path, target)
    return publish(gateway, target)


async def test_reconnect_to_pending_published_comparison(published_lab):
    args = {"request_id": "comparison-one"}
    async with stock_session(published_lab) as client:
        pending = await client.call_tool("compare_runs", args)
        assert not pending.is_error, pending.content
        assert pending.structured_content["status"] == "input_required"
    async with stock_session(published_lab) as client:
        resumed = await client.call_tool("compare_runs", {**args, "job_action": "status"})
        assert resumed.structured_content == pending.structured_content


async def test_same_answer_reopens_one_terminal_finding(published_lab):
    args = {"request_id": "two"}
    async with stock_session(published_lab) as client:
        await client.call_tool("compare_runs", args)
        result = await client.call_tool(
            "compare_runs", {**args, "job_action": "answer", "units": "ms"}
        )
        assert result.structured_content["status"] == "completed"
        assert result.content[0].text.endswith("250 ms")
    async with stock_session(published_lab) as client:
        replay = await client.call_tool(
            "compare_runs", {**args, "job_action": "answer", "units": "s"}
        )
        assert replay.structured_content == result.structured_content
        assert replay.content == result.content


@asynccontextmanager
async def serving(server):
    from app.bridge.host import build_proxy
    from app.bridge.spec import bridge_payload
    from app.db.models import Server
    from app.runners import build_spec
    from fastmcp.utilities.tests import asgi_server

    spec = bridge_payload(
        build_spec(Server(**server)), name=server["slug"], mcp_http=True, rest_openapi=False
    )
    async with asgi_server(build_proxy(spec)) as edge:
        yield edge


async def test_ordinary_job_requires_original_credential(published_lab):
    args = {"request_id": "same-public-id"}
    async with serving(published_lab) as edge:
        async with edge.client(auth="alice") as alice:
            question = await alice.call_tool("compare_runs", args)
            assert question.structured_content["status"] == "input_required"
        async with edge.client(auth="bob") as bob:
            result = await bob.call_tool(
                "compare_runs", {**args, "job_action": "status"}, raise_on_error=False
            )
            assert result.is_error and "unavailable" in result.content[0].text


async def test_stock_task_reconnects_to_same_ordinary_job(published_lab, tasks_sdk):
    args = {"request_id": "native-reconnect"}

    async def answer(*_):
        return {"units": "s"}

    async with serving(published_lab) as edge:
        async with edge.client(auth="alice") as original:
            task = await tasks_sdk.call_tool_task(original, "compare_runs", args)
            receipt = task.create_result
        async with edge.client(auth="alice", elicitation_handler=answer) as back:
            resumed = tasks_sdk.ToolTask(back, "compare_runs", receipt)
            result = await asyncio.wait_for(resumed.result(), 10)
            assert result.structured_content["requested_units"] == "s"
        async with edge.client(auth="alice", mode="legacy") as plain:
            saved = await plain.call_tool("compare_runs", {**args, "job_action": "status"})
            assert saved.structured_content == result.structured_content


async def test_review_resource_asks_before_reading_the_selected_finding(published_lab):
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport
    from app.db.models import Server
    from app.runners import build_spec

    seen = []

    async def seconds(message, *_):
        seen.append(message)
        return {"units": "s"}

    spec = build_spec(Server(**published_lab))
    async with Client(
        StdioTransport(command=spec.command, args=spec.args), elicitation_handler=seconds
    ) as client:
        finding = await client.call_tool("compare_runs", {"units": "ms"})
        data = finding.structured_content
        uri = f"notebook://runs/{data['publication_revision']}/{data['revision']}/review"
        (review,) = await client.read_resource(uri)
        assert seen == ["North research.ipynb: choose units (ms or s)."]
        assert "north-a" in review.text and "250 ms" in review.text


async def test_declining_published_review_prompt_returns_no_finding(published_lab):
    from mcp.shared.exceptions import MCPError
    from mcp.types import ElicitResult

    seen = []

    async def refuse(message, *_):
        seen.append(message)
        return ElicitResult(action="decline")

    async with serving(published_lab) as edge, edge.client(elicitation_handler=refuse) as client:
        data = (await client.call_tool("compare_runs", {"units": "ms"})).structured_content
        with pytest.raises(MCPError, match="decline"):
            await client.get_prompt("cite_comparison", {"notebook_revision": data["revision"]})
        assert seen == ["North research.ipynb: choose units (ms or s)."]


async def test_stale_job_answer_leaves_the_current_question_pending(published_lab):
    args = {"request_id": "pin-before-answer"}
    async with stock_session(published_lab) as client:
        await client.call_tool("compare_runs", args)
        stale = await client.call_tool(
            "compare_runs",
            {
                **args,
                "job_action": "answer",
                "units": "s",
                "answer_for": "previous.revision",
            },
        )
        assert stale.is_error and "changed" in stale.content[0].text
        saved = await client.call_tool("compare_runs", {**args, "job_action": "status"})
        assert saved.structured_content["status"] == "input_required"


async def test_competing_answers_claim_one_worker_start(published_lab):
    args = {"request_id": "two-answers"}
    async with stock_session(published_lab) as first, stock_session(published_lab) as retry:
        question = await first.call_tool("compare_runs", args)
        assert question.structured_content["starts"] == 0
        replies = await asyncio.gather(
            *(
                client.call_tool("compare_runs", {**args, "job_action": "answer", "units": units})
                for client, units in ((first, "ms"), (retry, "s"))
            )
        )
        saved = await first.call_tool("compare_runs", {**args, "job_action": "status"})
        assert saved.structured_content["status"] == "completed"
        assert saved.structured_content["starts"] == 1
        assert any(r.structured_content == saved.structured_content for r in replies)
        assert all(r.structured_content["status"] in ("working", "completed") for r in replies)


async def test_review_prompt_respects_hidden_comparison(published_lab):
    from mcp.shared.exceptions import MCPError

    async with stock_session(published_lab) as client:
        pending = await client.call_tool("compare_runs", {"request_id": "lookup"})
        revision = pending.structured_content["revision"]
    asked = []

    async def accept(*_):
        asked.append(True)
        return {"units": "ms"}

    hidden = {**published_lab, "disabled_tools": ["compare_runs"]}
    async with serving(hidden) as edge, edge.client(elicitation_handler=accept) as client:
        with pytest.raises(MCPError, match="unavailable"):
            await client.get_prompt("cite_comparison", {"notebook_revision": revision})
        assert not asked


async def test_completed_comparison_includes_a_two_bar_static_preview(published_lab):
    async with stock_session(published_lab) as client:
        result = await client.call_tool("compare_runs", {"request_id": "plot", "units": "ms"})
        finding = result.content[0]
        assert finding.text.endswith("250 ms")
        assert (finding.meta or {}).get("mcpelevator.io/run-plot") == {
            "labels": ["north-a", "north-b"], "values": [450, 200], "units": "ms",
        }
