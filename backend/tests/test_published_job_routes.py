"""Live group qualification with two separately owned, published Procedures."""

import asyncio
import hashlib
import importlib
import json
import os
import secrets
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from mcp.shared.exceptions import MCPError
from mcp.types import ElicitResult
from test_notebook_tasks import tasks_sdk


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def labs(tmp_path_factory):
    data = tmp_path_factory.mktemp("published-labs")
    backend = Path(__file__).resolve().parents[1]
    with pytest.MonkeyPatch.context() as patcher:
        patcher.syspath_prepend(str(backend.parent / "scripts"))
        runner = importlib.import_module("qualify-two-labs")
        import published_lab_qualification as lab
    gateway_data = data / "gateway"
    admin = secrets.token_urlsafe(32)
    env = {
        **os.environ,
        "MCPE_ADMIN_TOKEN": admin,
        "MCPE_DATA_DIR": str(gateway_data),
        "MCPE_PORT_RANGE_START": os.getenv("MCPE_JOB_TEST_PORT_START", "28730"),
        "MCPE_PORT_RANGE_END": os.getenv("MCPE_JOB_TEST_PORT_END", "28749"),
        "MCPE_IDLE_TIMEOUT_S": "0",
        "MCPE_CATALOG_MIRROR": "false",
        "MCPE_CONTROL_MCP": "false",
    }
    with runner.run_gateway(backend, env, None) as (base, gateway):
        await runner.wait_http(base + "/api/health", gateway)
        async with httpx.AsyncClient(
            base_url=base, headers=lab.bearer(admin), timeout=45, trust_env=False
        ) as http:
            await lab.request(
                http,
                "PATCH",
                "/api/settings",
                json={"control_plane_auth": "always", "default_auth_provider": "bearer"},
            )
            await lab.install_examples(http, data, gateway_data)
            servers = {}
            notebooks = {}
            revisions = {}
            owners = {}
            for label, notebook in runner.write_notebooks(data / "notebooks").items():
                revisions[label] = hashlib.sha256(notebook.read_bytes()).hexdigest()
                owner = await lab.owner(http, label)
                owners[label] = owner
                target = await lab.request(
                    http,
                    "POST",
                    "/api/servers",
                    headers=owner,
                    json={"name": "Lab", "runner": "remote", "command": "http://127.0.0.1:9/mcp"},
                )
                workspace = gateway_data / "workspaces" / lab.PROVIDER / target["id"] / "0"
                workspace.mkdir(parents=True)
                notebooks[label] = notebook.rename(workspace / notebook.name)
                preview = await lab.request(
                    http,
                    "POST",
                    lab.PROCEDURE + "/preview",
                    headers=owner,
                    json={
                        "target": target["id"],
                        "input": lab.authored_input(label, lab.EXPECTED[label][0]),
                    },
                )
                receipt = await lab.request(
                    http,
                    "POST",
                    lab.PROCEDURE + "/commit",
                    headers=owner,
                    json={"preview_id": preview["preview_id"]},
                )
                servers[label] = await lab.enable(http, owner, receipt)
            await lab.request(
                http,
                "PUT",
                "/api/groups/" + lab.GROUP,
                json={"members": [s["id"] for s in servers.values()]},
            )
            readers = {label: await lab.token(http, "group:" + lab.GROUP) for label in servers}

            def client(label, **options):
                return Client(
                    StreamableHttpTransport(base + lab.ROUTE, auth=readers[label]), **options
                )

            yield SimpleNamespace(
                client=client, base=base, owners=owners, admin=lab.bearer(admin),
                data_dir=gateway_data, notebooks=notebooks,
                servers=servers,
                revisions=revisions,
                tools={k: lab.tool_name(v, lab.ROUTE) for k, v in servers.items()},
            )


async def test_two_published_jobs_on_group(labs, tasks_sdk):
    args = {"request_id": "shared-id"}
    north, south = labs.tools["north"], labs.tools["south"]
    answers = []

    def handler(label, units):
        async def respond(message, *_):
            assert message == f"{label} research.ipynb: choose units (ms or s)."
            answers.append(label)
            return {"units": units}

        return respond

    async with labs.client("north") as first, labs.client("south") as second:
        one = await tasks_sdk.call_tool_task(first, north, args)
        two = await tasks_sdk.call_tool_task(second, south, args)
        assert one.create_result.status == two.create_result.status == "input_required"
    async with (
        labs.client("north", elicitation_handler=handler("North", "ms")) as back,
        labs.client("south", elicitation_handler=handler("South", "s")) as other,
    ):
        with pytest.raises(MCPError, match="unavailable"):
            await tasks_sdk.ToolTask(other, north, one.create_result).status()
        b = await tasks_sdk.ToolTask(other, south, two.create_result).result()
        a = await tasks_sdk.ToolTask(back, north, one.create_result).result()
        assert answers == ["South", "North"]
        for label, result, delta in (("north", a, 250), ("south", b, 0.5)):
            assert result.structured_content["revision"] == labs.revisions[label]
            assert result.structured_content["starts"] == 1
            assert result.structured_content["delta"] == delta
            assert (
                result.structured_content["publication_revision"] == labs.servers[label]["command"]
            )
            assert result.structured_content["cells"] == [label + "-a", label + "-b"]
    async with labs.client("north", mode="legacy") as plain:
        result = await plain.call_tool(north, {**args, "job_action": "status"})
        assert result.structured_content == a.structured_content


async def _review(labs, label, method, client):
    tool = labs.tools[label]
    if method == "tools/call":
        return (await client.call_tool(tool, {})).content[0].text
    data = (
        await client.call_tool(tool, {"request_id": "review-revision", "job_action": "start"})
    ).structured_content
    slug = labs.servers[label]["slug"]
    if method == "resources/read":
        uri = f"notebook://{slug}/runs/{data['publication_revision']}/{data['revision']}/review"
        return (await client.read_resource(uri))[0].text
    prompt = await client.get_prompt(
        slug + "_cite_comparison", {"notebook_revision": data["revision"]}
    )
    return prompt.messages[0].content.text


async def _two_reviews(labs, method, decline):
    asked = {label: asyncio.Event() for label in labs.tools}
    allow = {label: asyncio.Event() for label in labs.tools}

    async def read(label):
        async def answer(message, *_):
            assert message == f"{label.title()} research.ipynb: choose units (ms or s)."
            asked[label].set()
            await allow[label].wait()
            if label == "north" and decline:
                return ElicitResult(action="decline")
            return {"units": "s" if label == "south" else "ms"}

        async with labs.client(label, elicitation_handler=answer) as client:
            return await _review(labs, label, method, client)

    async with asyncio.timeout(20), asyncio.TaskGroup() as group:

        async def north():
            if decline and method == "tools/call":
                assert await read("north") == "decline"
            elif decline:
                with pytest.raises(MCPError, match="decline"):
                    await read("north")
            else:
                assert "north-a − north-b = 250 ms" in await read("north")

        north_review = group.create_task(north())
        south = group.create_task(read("south"))
        await asyncio.gather(*(event.wait() for event in asked.values()))
        if decline:
            allow["north"].set()
            await north_review
            assert not south.done()
        allow["south"].set()
        assert "south-a − south-b = 0.5 s" in await south
        allow["north"].set()


async def test_group_review_resource_answers_reverse_then_declines(labs):
    await _two_reviews(labs, "resources/read", False)
    await _two_reviews(labs, "resources/read", True)


async def test_group_review_prompt_answers_reverse_then_declines(labs):
    await _two_reviews(labs, "prompts/get", False)
    await _two_reviews(labs, "prompts/get", True)


async def test_group_decline_and_cancel_preserve_an_answerable_sibling(labs, tasks_sdk):
    from fastmcp.exceptions import ToolError

    async def decline(*_):
        return ElicitResult(action="decline")

    async with (
        labs.client("north", elicitation_handler=decline) as north,
        labs.client("south", mode="legacy") as plain,
    ):
        tool = labs.tools["north"]
        sibling = labs.tools["south"]
        args = {"request_id": "refusal"}
        await plain.call_tool(sibling, args)
        first = await tasks_sdk.call_tool_task(north, tool, args)
        with pytest.raises(ToolError, match="cancelled"):
            await first.result()
        second = await tasks_sdk.call_tool_task(north, tool, {"request_id": "cancel"})
    async with labs.client("north") as back:
        resumed = tasks_sdk.ToolTask(back, tool, second.create_result)
        await resumed.cancel()
        assert (await resumed.status()).status == "cancelled"
        for key, expected in (("refusal", "declined"), ("cancel", "cancelled")):
            replay = await back.call_tool(
                tool, {"request_id": key, "job_action": "answer", "units": "ms"}
            )
            assert replay.structured_content["status"] == expected
            assert replay.structured_content["starts"] == 0
            assert "delta" not in replay.structured_content
    async with labs.client("south", mode="legacy") as back:
        assert (await back.call_tool(sibling, {**args, "job_action": "status"})).structured_content[
            "status"
        ] == "input_required"
        result = await back.call_tool(sibling, {**args, "job_action": "answer", "units": "s"})
        assert result.content[0].text == "South research.ipynb: south-a − south-b = 0.5 s"


async def test_group_foreground_comparison_answers_reverse_then_declines(labs):
    await _two_reviews(labs, "tools/call", False)
    await _two_reviews(labs, "tools/call", True)


async def test_unattended_group_reader_opens_the_cited_source(labs):
    import json

    async with labs.client("north", mode="legacy") as reader:
        tool = labs.tools["north"]
        question = await reader.call_tool(tool, {})
        assert question.structured_content["choices"] == ["ms", "s"]
        result = await reader.call_tool(
            tool, {"units": "ms", "answer_for": question.structured_content["answer_for"]}
        )
        source = next(
            block
            for block in result.content
            if getattr(block, "mime_type", None) == "application/json"
        )
        (cited,) = await reader.read_resource(source.uri)
        data = json.loads(cited.text)
        assert data["revision"] == result.structured_content["revision"]
        assert [c["id"] for c in data["cells"]] == ["north-a", "north-b"]


async def test_dashboard_offers_the_exact_cited_revision(labs):
    route = f"/api/servers/{labs.servers['north']['id']}/tools/compare_runs/call"
    async with httpx.AsyncClient(base_url=labs.base, headers=labs.owners["north"]) as dashboard:
        response = await dashboard.post(route, json={"arguments": {"units": "ms"}})
        result = response.raise_for_status().json()
        source = next(item for item in result["content"] if item.get("name") == "Cited notebook cells")
        assert source["artifact"].get("revision") == labs.revisions["north"]
        assert source["artifact"]["kind"] == "source"
        assert source["artifact"]["handle"]


async def test_dashboard_comparisons_resume_in_each_callers_server_context(labs):
    path = f"/api/servers/{labs.servers['north']['id']}"
    async with httpx.AsyncClient(base_url=labs.base) as dashboard:
        scopes = []
        for caller, units in [(labs.owners["north"], "ms"), (labs.admin, "s")]:
            detail = (await dashboard.get(path, headers=caller)).raise_for_status().json()
            tool = next(t for t in detail["tools"] if t["name"] == "compare_runs")
            scope = tool.get("comparison_scope")
            assert scope
            scopes.append(scope)
            for action in ["start", "status"]:
                args = {"request_id": "dashboard-example", "job_action": action}
                if action == "start":
                    args["units"] = units
                response = await dashboard.post(
                    path + "/tools/compare_runs/call", headers=caller,
                    json={"comparison_scope": scope, "arguments": args},
                )
                result = response.raise_for_status().json()["structured_content"]
                assert (result["requested_units"], result["starts"]) == (units, 1)
        assert scopes[0] != scopes[1]


async def test_owner_reopens_after_replacing_the_browser_sign_in(labs):
    from datetime import datetime, timezone

    from app.auth import sign_in
    from sqlmodel import Session, create_engine

    server = labs.servers["north"]
    path = f"/api/servers/{server['id']}"
    engine = create_engine(f"sqlite:///{labs.data_dir}/mcpelevator.db")
    try:
        scopes = []
        for action in ["start", "status"]:
            # Supply a fresh synthetic IdP grant as the authentication fixture.
            # Discovery, CSRF, the job and logout use the running dashboard API.
            with Session(engine) as db:
                cookie = sign_in.start(db, server["owner_id"], sign_in.Grant(
                    "", "", datetime.now(timezone.utc)
                ), "synthetic")
            async with httpx.AsyncClient(base_url=labs.base, cookies={"mcpe_session": cookie}) as ui:
                status = (await ui.get("/api/auth/status")).raise_for_status().json()
                ui.headers["x-mcpe-csrf"] = status["csrf"]
                detail = (await ui.get(path)).raise_for_status().json()
                scope = next(t["comparison_scope"] for t in detail["tools"] if t["name"] == "compare_runs")
                scopes.append(scope)
                assert scope == scopes[0]
                args = {"request_id": "mobile-sign-in", "job_action": action}
                if action == "start":
                    args["units"] = "ms"
                response = await ui.post(path + "/tools/compare_runs/call", json={
                    "arguments": args, "comparison_scope": scope,
                })
                result = response.raise_for_status().json()["structured_content"]
                assert (result["status"], result["starts"], result["delta"]) == ("completed", 1, 250)
                (await ui.post("/api/auth/logout")).raise_for_status()
                assert (await ui.get(path)).status_code == 401
    finally:
        engine.dispose()


async def test_reopened_dashboard_job_cited_handle_after_native_source_change(labs):
    path = f"/api/servers/{labs.servers['north']['id']}"
    async with httpx.AsyncClient(
        base_url=labs.base, headers=labs.owners["north"], timeout=45, trust_env=False
    ) as ui:
        detail = (await ui.get(path)).raise_for_status().json()
        scope = next(t["comparison_scope"] for t in detail["tools"] if t["name"] == "compare_runs")

        async def job(action, **args):
            response = await ui.post(path + "/tools/compare_runs/call", json={
                "comparison_scope": scope,
                "arguments": {"request_id": "saved-source", "job_action": action, **args},
            })
            return response.raise_for_status().json()

        started = await job("start", units="ms")
        reopened = await job("status")
        receipt = reopened["structured_content"]
        assert receipt == started["structured_content"]
        assert (receipt["status"], receipt["starts"]) == ("completed", 1)
        source = next(b["artifact"] for b in reopened["content"] if b.get("name") == "Cited notebook cells")
        assert source["revision"] == labs.revisions["north"]
        read = {"handle": source["handle"]}
        endpoint = path + "/library/read"
        preview = (await ui.post(endpoint, json=read)).raise_for_status().json()
        assert preview["uri"] == source["uri"]
        cells = json.loads(preview["contents"][0]["text"])
        assert cells["revision"] == source["revision"]
        assert cells["cells"] == [
            {"id": "north-a", "source": "Run A: 450 ms"},
            {"id": "north-b", "source": "Run B: 0.2 s"},
        ]

        notebook = labs.notebooks["north"]
        original = notebook.read_bytes()
        updated = original.replace(b"Run A: 450 ms", b"Run A: 900 ms")
        assert updated != original
        try:
            notebook.write_bytes(updated)
            stale = await ui.post(endpoint, json=read)
            assert stale.status_code in (404, 502)
            assert set(stale.json()) == {"detail"}
            assert "900 ms" not in stale.text
        finally:
            notebook.write_bytes(original)
        restored = (await ui.post(endpoint, json=read)).raise_for_status()
        assert restored.json() == preview
