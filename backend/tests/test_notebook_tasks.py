"""A separately implemented MCP Tasks publisher behind a remote Server."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx2
import pytest
import test_group_content
from app.bridge import host
from conftest import mint_token
from fastmcp import Client, Context
from fastmcp.client.transports import StreamableHttpTransport
from mcp.shared.exceptions import MCPError
from notebook_stdio_fixture import publisher

group = test_group_content.group
operator = test_group_content.operator


@pytest.fixture(scope="module")
def tasks_sdk():
    # Importing the official Tasks client opts *every* FastMCP Client in this
    # process in. Keep its registration local to the qualification suite.
    from fastmcp.client import extension_hooks

    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(
            extension_hooks,
            "_internal_client_extension_factories",
            list(extension_hooks._internal_client_extension_factories),
        )
        import fastmcp_tasks
        from fastmcp_tasks.client import _build_tasks_client_extension

        extension_hooks.register_internal_client_extension_factory(_build_tasks_client_extension)
        yield fastmcp_tasks


def http_transport(app, token=None, path="/mcp"):
    def factory(**kwargs):
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), **kwargs)

    return StreamableHttpTransport(
        f"http://127.0.0.1{path}",
        auth=token,
        httpx_client_factory=factory,
    )


@asynccontextmanager
async def remote_bridge(lab="North", add_tool=None, *, json_response=True):
    notebook = publisher(lab, tasks=True)
    if add_tool:
        notebook.tool(add_tool)
    upstream = notebook.http_app(stateless_http=True, json_response=json_response)
    async with upstream.router.lifespan_context(upstream):
        with patch.object(host, "_build_transport", return_value=http_transport(upstream)):
            proxy = host.build_proxy({"transport": "streamable-http", "name": lab})
        edge = proxy.http_app(stateless_http=True, json_response=json_response)
        async with edge.router.lifespan_context(edge):
            yield edge


async def test_tasks_client_receives_the_remote_job_handle(tasks_sdk):
    async with remote_bridge() as edge, Client(http_transport(edge)) as rich:
        task = await tasks_sdk.call_tool_task(rich, "compare", {"units": "ms"})
        assert task.task_id


async def test_tasks_client_can_answer_an_ordinary_tools_roots_request(tasks_sdk):
    from fastmcp.utilities.tests import asgi_server

    notebook = publisher("North", tasks=True)

    @notebook.tool
    async def workspace(ctx: Context) -> str:
        roots = await ctx.session.list_roots()
        return str(roots.roots[0].uri)

    async with asgi_server(notebook, stateless_http=False) as upstream:
        with patch.object(host, "_build_transport", return_value=upstream.transport()):
            proxy = host.build_proxy({"transport": "streamable-http", "name": "North"})
        async with asgi_server(proxy) as edge, edge.client(roots=["file:///lab"]) as rich:
            result = await rich.call_tool("workspace", {})
            assert result.content[0].text == "file:///lab"


async def test_new_client_polls_the_same_terminal_finding(tasks_sdk):
    async with remote_bridge() as edge:
        async with Client(http_transport(edge, "alice")) as alice:
            task = await tasks_sdk.call_tool_task(alice, "compare", {"units": "ms"})
        async with Client(http_transport(edge, "bob")) as bob:
            with pytest.raises(MCPError, match="Task lost or unavailable"):
                await tasks_sdk.ToolTask(bob, "compare", task.create_result).status()
        async with Client(http_transport(edge, "alice")) as back:
            result = await asyncio.wait_for(
                tasks_sdk.ToolTask(back, "compare", task.create_result).result(), 10
            )
            assert result.content[0].text == "North cells A–B: 250 ms"
        async with Client(http_transport(edge, "alice"), mode="legacy") as plain:
            status = await plain.call_tool("status", {"job": result.structured_content["job"]})
            assert status.content[0].text == "North cells A–B: 250 ms"


async def test_task_update_delivers_the_answer_to_the_remote_worker(tasks_sdk):
    async def seconds(*_):
        return {"units": "s"}

    async with (
        remote_bridge() as edge,
        Client(http_transport(edge), elicitation_handler=seconds) as rich,
    ):
        task = await tasks_sdk.call_tool_task(rich, "compare", {}, timeout=10)
        result = await task.result()
        assert result.content[0].text == "North cells A–B: 0.25 s"


async def test_cancelling_an_unanswered_job_leaves_its_sibling_answerable(tasks_sdk):
    async def seconds(*_):
        return {"units": "s"}

    async with (
        remote_bridge() as edge,
        Client(http_transport(edge), elicitation_handler=seconds) as rich,
    ):
        cancelled = await tasks_sdk.call_tool_task(rich, "compare", {}, timeout=10)
        sibling = await tasks_sdk.call_tool_task(rich, "compare", {}, timeout=10)
        await cancelled.wait(state="input_required", timeout=10)
        await cancelled.cancel()
        assert (await cancelled.status()).status == "cancelled"
        assert (await sibling.result()).structured_content["sequence"] == 1


async def test_two_group_callers_answer_their_own_remote_tasks_in_reverse_order(tasks_sdk):
    from app.db import get_engine, repo
    from app.groups.hub import GroupHub
    from app.groups.route import GroupDispatch
    from conftest import mint_token
    from sqlmodel import Session
    from starlette.applications import Starlette
    from starlette.routing import Mount
    from test_groups import _endpoints, _mk_server, _write_groups

    with Session(get_engine()) as db:
        north = _mk_server(db, "North")
        south = _mk_server(db, "South")
    _write_groups({"labs": [north.id, south.id]}, default_auth_provider="bearer")
    alice, bob = mint_token("group:labs"), mint_token("group:labs")

    async def seconds(*_):
        return {"units": "s"}

    async def milliseconds(*_):
        return {"units": "ms"}

    async with remote_bridge("North") as first, remote_bridge("South") as second:
        origins = {"up-north": first, "up-south": second}
        hub = GroupHub(
            transport_factory=lambda url: http_transport(origins[urlsplit(url).hostname])
        )
        app = Starlette(routes=[Mount("/g", GroupDispatch(hub))])
        app.state.supervisor = _endpoints(north, south)
        try:
            await hub.sync(app.state.supervisor)
            async with (
                Client(http_transport(app, alice, "/g/labs/mcp"), elicitation_handler=seconds) as a,
                Client(
                    http_transport(app, bob, "/g/labs/mcp"), elicitation_handler=milliseconds
                ) as b,
            ):
                one = await tasks_sdk.call_tool_task(a, "north_compare", {}, timeout=10)
                two = await tasks_sdk.call_tool_task(b, "south_compare", {}, timeout=10)
                await one.wait(state="input_required", timeout=10)
                await two.wait(state="input_required", timeout=10)
                with pytest.raises(MCPError, match="Task lost or unavailable"):
                    await tasks_sdk.ToolTask(b, "north_compare", one.create_result).status()
                assert (await two.result()).content[0].text == "South cells A–B: 250 ms"
                assert (await one.result()).content[0].text == "North cells A–B: 0.25 s"
        finally:
            await hub.close()
            _write_groups({}, default_auth_provider="none")
            with Session(get_engine()) as db:
                repo.delete_server(db, north.id)
                repo.delete_server(db, south.id)


async def test_foreground_notifications_reach_the_tasks_client_across_an_input_round_trip(tasks_sdk):
    from mcp.types import ElicitRequest, ElicitRequestFormParams, InputRequiredResult

    async def confirm(ctx: Context) -> str | InputRequiredResult:
        if ctx.input_responses:
            await ctx.info("using the supplied units", logger_name="notebook")
            await ctx.report_progress(2, 2, "confirmed")
            return ctx.input_responses["units"].content["units"]
        await ctx.report_progress(1, 2, "choosing units")
        await ctx.warning("units missing", logger_name="notebook")
        request = ElicitRequestFormParams(
            message="Units?",
            requested_schema={
                "type": "object",
                "properties": {"units": {"type": "string"}},
            },
        )
        return InputRequiredResult(input_requests={"units": ElicitRequest(params=request)})

    async def seconds(*_):
        return {"units": "s"}

    progress = []

    async def record_progress(value, total, message):
        progress.append((value, total, message))

    logs = []

    async def record_log(message):
        logs.append((message.level, message.logger, message.data["msg"]))

    async with remote_bridge(add_tool=confirm, json_response=False) as edge:
        async with Client(
            http_transport(edge), elicitation_handler=seconds, log_handler=record_log
        ) as rich:
            result = await rich.call_tool_mcp("confirm", {}, progress_handler=record_progress)
            assert result.content[0].text == "s"
    assert progress == [(1, 2, "choosing units"), (2, 2, "confirmed")]
    assert logs == [
        ("warning", "notebook", "units missing"),
        ("info", "notebook", "using the supplied units"),
    ]


async def test_task_handle_from_a_previous_bridge_returns_explicit_loss(tasks_sdk):
    async with remote_bridge() as edge, Client(http_transport(edge)) as rich:
        original = await tasks_sdk.call_tool_task(rich, "compare", {"units": "ms"})
    async with remote_bridge() as restarted, Client(http_transport(restarted)) as back:
        with pytest.raises(MCPError, match="Task lost or unavailable"):
            await tasks_sdk.ToolTask(back, "compare", original.create_result).status()


async def test_missing_handler_then_decline_does_not_start_the_comparison(tasks_sdk):
    from fastmcp.exceptions import ToolError
    from mcp.types import ElicitResult

    async def decline(*_):
        return ElicitResult(action="decline")

    async with remote_bridge() as edge:
        async with Client(http_transport(edge)) as unattended:
            task = await tasks_sdk.call_tool_task(unattended, "compare", {}, timeout=10)
            with pytest.raises(ToolError, match="no elicitation handler"):
                await task.result()
        async with Client(http_transport(edge), elicitation_handler=decline) as back:
            resumed = tasks_sdk.ToolTask(back, "compare", task.create_result)
            assert (await resumed.result()).content[0].text == "decline"
            following = await back.call_tool("compare", {"units": "ms"})
            assert following.structured_content["sequence"] == 1


@asynccontextmanager
async def chart_publisher(group, tasks_sdk):
    from types import SimpleNamespace

    from fastmcp import FastMCP
    from mcp import types
    from test_groups import _write_groups

    chart_uri = "notebook://lab/chart"
    peer = FastMCP("west")
    peer.add_extension(tasks_sdk.TasksExtension(url="memory://", name="west"))

    @peer.tool(task=True)
    async def plot() -> list[types.ContentBlock]:
        return [types.ResourceLink(type="resource_link", uri=chart_uri, name="chart")]

    @peer.resource(chart_uri)
    def chart() -> str:
        return "west chart"

    edge = peer.http_app(stateless_http=True, json_response=True)
    group.peers["up-west"] = SimpleNamespace(
        respond=httpx2.ASGITransport(app=edge).handle_async_request
    )
    await group.mount(group.labs[0])
    _write_groups({"labs": [group.labs[0].id]}, default_auth_provider="bearer")
    async with edge.router.lifespan_context(edge):
        yield group


async def test_completed_group_task_chart_is_bound_to_its_caller(group, tasks_sdk):
    async with chart_publisher(group, tasks_sdk) as chart_group:
        async with chart_group.caller(
            {"authorization": "Bearer " + mint_token("group:labs")}
        ) as alice:
            task = await tasks_sdk.call_tool_task(alice, "west_plot", {}, timeout=10)
            uri = (await task.result()).content[0].uri
            assert (await alice.read_resource(uri))[0].text == "west chart"
        async with chart_group.caller(
            {"authorization": "Bearer " + mint_token("group:labs")}
        ) as bob:
            with pytest.raises(MCPError, match="Resource not found|unavailable"):
                await bob.read_resource(uri)


async def test_group_task_cannot_issue_a_fresh_chart_grant_after_owner_transfer(
    group, operator, tasks_sdk
):
    async with chart_publisher(group, tasks_sdk) as chart_group:
        admin, _, _ = operator
        west = chart_group.labs[0]
        path = f"/api/servers/{west.id}"
        user = admin.post(
            "/api/users", json={"name": "new lab owner", "role": "member"}
        )
        assert user.status_code == 201, user.text
        uid = user.json()["id"]
        try:
            async with chart_group.caller(
                {"authorization": "Bearer " + mint_token("group:labs")}
            ) as alice:
                task = await tasks_sdk.call_tool_task(
                    alice, "west_plot", {}, timeout=10
                )
                assert admin.patch(path, json={"owner_id": uid}).is_success
                await chart_group.mount(west)
                with pytest.raises(MCPError, match="Task lost or unavailable"):
                    await task.result()
        finally:
            admin.patch(path, json={"owner_id": None})
            admin.delete(f"/api/users/{uid}")


async def test_saved_group_task_cannot_grant_a_chart_after_bridge_restart(group, tasks_sdk):
    from copy import copy

    async with (
        chart_publisher(group, tasks_sdk) as chart_group,
        chart_group.caller({"authorization": "Bearer " + mint_token("group:labs")}) as alice,
    ):
        task = await tasks_sdk.call_tool_task(alice, "west_plot", {}, timeout=10)
        assert (await task.result()).content[0].uri
        # A fresh bridge fronts the same remote notebook, which still knows the task ID.
        chart_group.peers["up-west"] = copy(chart_group.peers["up-west"])
        await chart_group.mount(chart_group.labs[0])
        resumed = tasks_sdk.ToolTask(alice, "west_plot", task.create_result)
        with pytest.raises(MCPError, match="Task lost or unavailable"):
            await resumed.result()
