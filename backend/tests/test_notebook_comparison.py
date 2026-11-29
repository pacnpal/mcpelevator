"""Qualify notebook comparisons with SDK clients of the bridge's MCP endpoint."""

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

from app.bridge import host
from fastmcp import Client
from mcp.types import ElicitResult, InputRequiredResult
from notebook_stdio_fixture import publisher


@asynccontextmanager
async def bridge(lab):
    spec = {
        "name": lab,
        "command": sys.executable,
        "args": [str(Path(__file__).with_name("notebook_stdio_fixture.py")), lab],
        "serialize_client_requests": True,
    }
    # Keep the real transport solely to close its child at teardown.
    transport = host._build_transport(spec)
    with patch.object(host, "_build_transport", return_value=transport):
        proxy = host.build_proxy(spec)
    try:
        yield proxy
    finally:
        await transport.disconnect()


async def manual_answer(*args):
    raise AssertionError("this client answers the returned question on a later call")


async def ask(client):
    pending = await client.session.call_tool("compare", {}, allow_input_required=True)
    assert isinstance(pending, InputRequiredResult), pending
    return pending


async def answer(client, pending, units):
    (key,) = pending.input_requests
    return await client.session.call_tool(
        "compare",
        {},
        request_state=pending.request_state,
        input_responses={key: ElicitResult(action="accept", content={"units": units})},
    )


async def test_two_notebooks_answer_outstanding_comparisons_in_reverse_order():
    async with bridge("North") as north, bridge("South") as south:
        async with (
            Client(north, elicitation_handler=manual_answer) as alice,
            Client(south, elicitation_handler=manual_answer) as bob,
        ):
            first = await ask(alice)
            second = await ask(bob)
            assert (await answer(bob, second, "ms")).content[0].text == "South cells A–B: 250 ms"
            assert (await answer(alice, first, "s")).content[0].text == "North cells A–B: 0.25 s"


async def test_unanswered_comparisons_leave_the_notebook_without_a_finding():
    from mcp.types import ElicitResult

    async with bridge("North") as north:
        for action in ("decline", "cancel"):

            async def refuse(*args):
                return ElicitResult(action=action)

            async with Client(north, elicitation_handler=refuse) as client:
                reply = await client.call_tool("compare", {})
                assert reply.content[0].text == action
        async with Client(north) as client:
            finding = await client.call_tool("compare", {"units": "ms"})
            assert finding.structured_content["sequence"] == 1


async def test_plain_client_can_supply_the_missing_units_without_a_handler():
    async with bridge("North") as north, Client(north) as plain:
        choice = await plain.call_tool("compare", {})
        assert choice.content[0].text == "Choose units: ms or s"
        finding = await plain.call_tool("compare", {"units": "ms"})
        assert finding.content[0].text == "North cells A–B: 250 ms"


async def test_reconnect_reads_the_original_job_and_a_retry_starts_only_one():
    args = {"request_id": "same-submission", "units": "ms"}
    async with bridge("North") as north:
        async with Client(north) as plain:
            original = (await plain.call_tool("compare", args)).structured_content
        async with Client(north) as reconnected:
            replay = (await reconnected.call_tool("compare", args)).structured_content
            assert original == replay
            status = await reconnected.call_tool("status", {"job": original["job"]})
            assert status.content[0].text == "North cells A–B: 250 ms"
            other = await reconnected.call_tool("compare", {**args, "request_id": "another"})
            assert other.structured_content["sequence"] == 2


async def test_overlapping_retries_receive_the_same_comparison_receipt():
    notebook = publisher("North")
    both_asked = asyncio.Barrier(2)

    async def choose_units(*_):
        await both_asked.wait()
        return {"units": "ms"}

    async with (
        Client(notebook, mode="legacy", elicitation_handler=choose_units) as first,
        Client(notebook, mode="legacy", elicitation_handler=choose_units) as retry,
        asyncio.timeout(10),
    ):
        args = {"request_id": "overlap"}
        original, replay = await asyncio.gather(
            first.call_tool("compare", args), retry.call_tool("compare", args)
        )
        assert original.structured_content == replay.structured_content
        assert original.structured_content["sequence"] == 1


async def test_restarted_notebook_reports_the_ephemeral_job_lost():
    async with bridge("South") as south, Client(south) as client:
        receipt = (await client.call_tool("compare", {"units": "s"})).structured_content
    async with bridge("South") as restarted, Client(restarted) as client:
        status = await client.call_tool("status", {"job": receipt["job"]})
        assert status.content[0].text == "Job lost or unavailable"


async def select_cells_and_units(message, *_):
    return {"choice": {"Which cells?": "A–B", "Which units?": "ms"}[message]}


async def test_resource_read_resumes_across_both_choices():
    async with (
        bridge("North") as north,
        Client(north, elicitation_handler=select_cells_and_units) as client,
    ):
        result = await client.read_resource("notebook://revision/7")
        assert result[0].text == "North rev 7: A–B in ms"


async def test_prompt_resumes_across_both_choices():
    async with (
        bridge("South") as south,
        Client(south, elicitation_handler=select_cells_and_units) as client,
    ):
        result = await client.get_prompt("cite")
        assert result.messages[0].content.text == "Cite South rev 7: A–B in ms"
