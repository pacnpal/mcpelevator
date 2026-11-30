"""Exercise separately installed authors through gateway approval and publication."""

import json
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import test_runbook_publication
from app.config import get_settings
from app.main import app
from conftest import LOOPBACK, mint_token
from fastapi.testclient import TestClient

named_owners = test_runbook_publication.owners

SDK = Path(__file__).parents[1] / "sdk"
PLUGINS = "/api/settings/plugins"


@pytest.fixture(scope="module")
def projects(tmp_path_factory):
    root = tmp_path_factory.mktemp("authors")
    subprocess.run(["bash", SDK / "tests/workflows/install.sh", root], check=True)
    return root


@pytest.fixture
def mount(projects, tmp_path, monkeypatch):
    monkeypatch.setattr("app.db._engine", None)
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)

    def install(example, language, *, author=None, **changes):
        folder = SDK / "examples" / example
        manifest = json.loads((folder / "manifest.json").read_text()) | changes
        path = tmp_path / "plugins" / manifest["id"] / (manifest["name"] + ".json")
        path.parent.mkdir(exist_ok=True, parents=True)
        if manifest.get("contracts") and not manifest.get("contributes"):
            path.write_text(json.dumps(manifest))
            return
        project = projects / language
        (project / "manifest.json").write_text(json.dumps(manifest))
        source = "plugin.py" if language == "python" else "plugin.mts"
        (project / source).write_text(
            author if author is not None else (folder / source).read_text()
        )
        cli = (
            "env/bin/mcpe-recipe"
            if language == "python"
            else "node_modules/.bin/mcpe-recipe"
        )
        with path.open("wb") as out:
            subprocess.run(
                [project / cli, "pack-blueprint", "manifest.json", source],
                cwd=project,
                check=True,
                stdout=out,
            )

    return install


@pytest.fixture
def gateway(mount):
    with TestClient(app, headers=LOOPBACK) as client:
        yield client


def test_operator_can_review_separately_packed_formatter(gateway, mount):
    mount("text-formatter", "typescript")
    inventory = gateway.get(PLUGINS).json()
    assert [(p["namespace"], p["name"], p["grants"]) for p in inventory] == [
        ("org.words", "formatters", [])
    ]


API = "/api/blueprints/org.flows/workflow-builder"


def approval(gateway, name):
    rows = {row["name"]: row for row in gateway.get(PLUGINS).json()}
    assert name in rows, f"Missing package {name} in {list(rows)}"
    row = rows[name]
    return gateway.put(
        f"{PLUGINS}/{row['namespace']}/{name}/approval",
        json={"digest": row["digest"], "grants": row["grants"]},
    )


def install_pair(gateway, mount, builder="python", **changes):
    provider = "typescript" if builder == "python" else "python"
    mount("text-formatter", provider)
    approval(gateway, "formatters").raise_for_status()
    mount("workflow-builder", builder, **changes)
    approval(gateway, "workflow-builder").raise_for_status()


def node(name="format", source="", prefix="Reviewed ", step="org.words/format"):
    return {"id": name, "source": source, "step": step, "prefix": prefix}


def review(gateway, *nodes):
    return gateway.post(
        API + "/preview", json={"input": {"title": "Review", "nodes": nodes}}
    )


def test_builder_previews_a_tool_using_an_approved_step(gateway, mount):
    install_pair(gateway, mount)
    result = review(gateway, node())
    assert result.status_code == 200, result.text
    assert result.json()["tools"] == ["run_workflow"]
    assert result.json()["preview_id"]


def test_preview_identifies_missing_step(gateway, mount):
    install_pair(gateway, mount)
    response = review(gateway, node(step="org.words/missing"))
    assert (response.status_code, response.json().get("detail")) == (
        422,
        "Missing workflow step: org.words/missing",
    )


def test_installed_step_requires_its_own_invocation_grant(gateway, mount):
    install_pair(
        gateway, mount, requests=["server.publish", "workflow.invoke:org.words/other"]
    )
    response = review(gateway, node())
    assert (response.status_code, response.json().get("detail")) == (
        403,
        "Invocation grant required: org.words/format",
    )


def test_step_identifier_collision_names_the_conflicting_step(gateway, mount):
    mount("text-formatter", "python")
    approval(gateway, "formatters").raise_for_status()
    mount("text-formatter", "typescript", name="another-package")
    response = approval(gateway, "another-package")
    assert (response.status_code, response.json()["detail"]) == (
        409,
        "Duplicate workflow step: org.words/format",
    )


def test_duplicate_node_id_is_reported(gateway, mount):
    install_pair(gateway, mount)
    response = review(gateway, node(), node())
    assert response.json().get("detail") == "Duplicate workflow node: format"


def test_graph_rejects_recursive_edges(gateway, mount):
    install_pair(gateway, mount)
    response = review(gateway, node("a", "b"), node("b", "a"))
    assert (response.status_code, response.json().get("detail")) == (
        422,
        "Recursive workflow",
    )


def test_input_fan_out_stops_at_four_branches(gateway, mount):
    install_pair(gateway, mount)
    response = review(gateway, *(node(name) for name in ["a", "b", "c", "d", "e"]))
    assert (response.status_code, response.json().get("detail")) == (
        422,
        "Workflow fan-out exceeds 4",
    )


def test_missing_edge_source_names_the_node(gateway, mount):
    install_pair(gateway, mount)
    response = review(gateway, node("leaf", "absent"))
    assert (response.status_code, response.json().get("detail")) == (
        422,
        "Missing workflow node: absent",
    )


def publish(gateway, *nodes):
    plan = review(gateway, *nodes)
    plan.raise_for_status()
    result = gateway.post(
        API + "/commit", json={"preview_id": plan.json()["preview_id"]}
    )
    result.raise_for_status()
    return gateway.get("/api/servers/" + result.json()["id"]).json()


@asynccontextmanager
async def stock_session(server):
    from app.db.models import Server
    from app.runners import build_spec
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    spec = build_spec(Server(**server))
    params = StdioServerParameters(command=spec.command, args=spec.args)
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        yield client


async def test_stock_client_invokes_typescript_formatter(gateway, mount):
    install_pair(gateway, mount)
    async with stock_session(publish(gateway, node())) as client:
        result = await client.call_tool("run_workflow", {"text": "  sample  "})
        assert result.content[0].text == "Reviewed sample"


async def test_python_formatter_works_with_typescript_builder(gateway, mount):
    install_pair(gateway, mount, builder="typescript")
    async with stock_session(publish(gateway, node(prefix="Draft: "))) as client:
        result = await client.call_tool("run_workflow", {"text": "  Minutes "})
    assert not result.is_error and result.content[0].text == "Draft: Minutes"


async def test_branches_follow_dependencies_and_return_leaves_in_id_order(
    gateway, mount
):
    install_pair(gateway, mount)
    server = publish(
        gateway,
        node("z", "start", "Z"),
        node("start", "", "!"),
        node("a", "start", "A"),
    )
    async with stock_session(server) as client:
        result = await client.call_tool("run_workflow", {"text": "go"})
    assert result.content[0].text == "A!go\nZ!go"


async def test_live_tool_reports_revoked_provider_grant(gateway, mount):
    install_pair(gateway, mount)
    async with stock_session(publish(gateway, node())) as client:
        ok = await client.call_tool("run_workflow", {"text": "sample"})
        assert not ok.is_error
        gateway.delete(PLUGINS + "/org.words/formatters/approval").raise_for_status()
        denied = await client.call_tool("run_workflow", {"text": "sample"})
    assert (
        denied.is_error
        and denied.content[0].text == "Workflow step approval changed: org.words/format"
    )


def test_author_can_discover_typed_steps_for_workflow_form(gateway, mount):
    install_pair(gateway, mount)
    [choice] = gateway.get("/api/blueprints?publishable=true").json()
    assert choice.get("workflowSteps") == [
        {"id": "org.words/format", "input": "string", "output": "string"}
    ]


def test_revoked_formatter_remains_visible_in_editable_graph(gateway, mount):
    install_pair(
        gateway, mount,
        requests=["server.plan", "server.publish", "workflow.invoke:org.words/format"],
    )
    server = publish(gateway, node())
    gateway.delete(PLUGINS + "/org.words/formatters/approval").raise_for_status()
    saved = gateway.get(API + "/servers/" + server["id"]).raise_for_status().json()
    assert (saved["workflowSteps"], saved["input"]["nodes"][0]["step"]) == (
        [],
        "org.words/format",
    )
    assert saved["missing_dependencies"] == ["org.words/formatters"]
    start = gateway.post("/api/servers/" + server["id"] + "/enable")
    assert (start.status_code, start.json()["detail"]) == (
        409,
        "Missing pinned dependencies: org.words/formatters",
    )


@pytest.mark.parametrize("builder", ["python", "typescript"])
def test_originating_server_token_reaches_only_its_published_workflow(
    gateway, mount, builder
):
    import time

    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    install_pair(gateway, mount, builder)
    server = publish(gateway, node())
    sibling = publish(gateway, node(prefix="Sibling "))
    route = "/s/" + server["slug"] + "/mcp"
    path = "/api/servers/" + server["id"]

    def credential(target):
        r = gateway.post(
            "/api/tokens", json={"scope": target["id"], "name": "workflow caller"}
        )
        r.raise_for_status()
        return {"Authorization": "Bearer " + r.json()["token"]}

    allowed = credential(server)
    assert gateway.post(route, headers=credential(sibling), json={}).status_code in (
        401,
        403,
    )

    async def call():
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers={**LOOPBACK, **allowed}
            ) as http,
            streamable_http_client("http://test" + route, http_client=http) as (
                read,
                write,
            ),
            ClientSession(read, write) as client,
        ):
            await client.initialize()
            assert [t.name for t in (await client.list_tools()).tools] == [
                "run_workflow"
            ]
            result = await client.call_tool("run_workflow", {"text": "  sample "})
            assert not result.is_error and result.content[0].text == "Reviewed sample"

    gateway.post(path + "/enable").raise_for_status()
    try:
        deadline = time.monotonic() + 45
        while (detail := gateway.get(path).json())["state"] != "running":
            assert not detail["last_error"] and time.monotonic() < deadline, detail[
                "last_error"
            ]
            time.sleep(0.1)
        gateway.portal.call(call)
    finally:
        gateway.post(path + "/disable").raise_for_status()


@pytest.mark.parametrize("provider", ["python", "typescript"])
async def test_provider_receives_only_selected_step_and_typed_input(
    gateway, mount, provider
):
    steps = [
        {"point": "workflow.step@1", "id": key, "input": "string", "output": "string"}
        for key in ["format", "quote"]
    ]
    author = (
        'def invoke(step, inputs):\n    return step + "/" + ",".join(sorted(inputs))'
        if provider == "python"
        else 'function invoke(step: string, input: object) { return step + "/" + Object.keys(input).sort().join(","); }'
    )
    mount("text-formatter", provider, contributes=steps, author=author)
    approval(gateway, "formatters").raise_for_status()
    mount(
        "workflow-builder",
        "typescript" if provider == "python" else "python",
        requests=["workflow.invoke:org.words/quote", "server.publish"],
    )
    approval(gateway, "workflow-builder").raise_for_status()
    async with stock_session(publish(gateway, node(step="org.words/quote"))) as client:
        result = await client.call_tool("run_workflow", {"text": "sample"})
    assert result.content[0].text == "org.words/quote/prefix,value"


def test_graph_depth_stops_at_eight_steps(gateway, mount):
    install_pair(gateway, mount)
    chain = [node(f"n{i}", f"n{i - 1}" if i else "") for i in range(9)]
    response = review(gateway, *chain)
    assert (response.status_code, response.json().get("detail")) == (
        422,
        "Workflow depth exceeds 8",
    )


def test_installed_typescript_sdk_types_the_builder_and_step(projects):
    project = projects / "typescript"
    for role, example in [
        ("provider", "text-formatter"),
        ("builder", "workflow-builder"),
    ]:
        (project / f"{role}.mts").write_bytes(
            (SDK / "examples" / example / "plugin.mts").read_bytes()
        )
    compiler = SDK.parents[1] / "frontend/node_modules/.bin/tsc"
    subprocess.run(
        [
            compiler,
            "--strict",
            "--noEmit",
            "--skipLibCheck",
            "--target",
            "esnext",
            "--module",
            "nodenext",
            "provider.mts",
            "builder.mts",
        ],
        cwd=project,
        check=True,
    )


def install_count_steps(gateway, mount):
    steps = [
        {
            "point": "workflow.step@1",
            "id": "count",
            "input": "string",
            "output": "integer",
        },
        {
            "point": "workflow.step@1",
            "id": "format",
            "input": "integer",
            "output": "string",
        },
    ]
    mount(
        "text-formatter",
        "python",
        contributes=steps,
        author='def invoke(step, inputs):\n    value = inputs["value"]\n    return len(value) if step.endswith("/count") else f"Length {value}"',
    )
    approval(gateway, "formatters").raise_for_status()
    mount(
        "workflow-builder",
        "typescript",
        requests=[
            "server.publish",
            "workflow.invoke:org.words/count",
            "workflow.invoke:org.words/format",
        ],
    )
    approval(gateway, "workflow-builder").raise_for_status()


async def test_integer_edge_passes_a_typed_value_to_the_formatter(gateway, mount):
    install_count_steps(gateway, mount)
    server = publish(
        gateway, node("size", step="org.words/count"), node("print", "size")
    )
    async with stock_session(server) as client:
        result = await client.call_tool("run_workflow", {"text": "abc"})
    assert result.content[0].text == "Length 3"


def test_incompatible_edge_identifies_the_source_and_expected_type(gateway, mount):
    install_count_steps(gateway, mount)
    response = review(gateway, node("wrong"))
    assert (response.status_code, response.json().get("detail")) == (
        422,
        "Input to wrong requires integer; workflow input supplies string",
    )


def test_only_originating_owner_can_publish_the_reviewed_workflow(
    gateway, mount, named_owners
):
    ada, bea = named_owners
    gateway.headers.update({"Authorization": "Bearer " + mint_token("control")})
    install_pair(gateway, mount)
    plan = gateway.post(
        API + "/preview",
        headers=ada,
        json={"input": {"title": "Ada's formatter", "nodes": [node()]}},
    ).json()
    body = {"preview_id": plan["preview_id"]}
    assert gateway.post(API + "/commit", headers=bea, json=body).status_code == 404
    result = gateway.post(API + "/commit", headers=ada, json=body)
    result.raise_for_status()
    assert (
        gateway.get(API + "/servers/" + result.json()["id"], headers=bea).status_code
        == 404
    )


def test_preview_discloses_resolved_formatter_graph(gateway, mount):
    install_pair(gateway, mount)
    response = review(gateway, node("end", "begin", "Done "), node("begin", prefix=""))
    assert response.json().get("workflow") == [
        {
            "id": "begin",
            "source": "",
            "prefix": "",
            "step": "org.words/format",
            "input": "string",
            "output": "string",
        },
        {
            "id": "end",
            "source": "begin",
            "prefix": "Done ",
            "step": "org.words/format",
            "input": "string",
            "output": "string",
        },
    ]


def test_upgrade_editor_offers_typed_steps_for_the_approved_builder(gateway, mount):
    install_pair(gateway, mount)
    server = publish(gateway, node())
    mount("workflow-builder", "python", version="2.0.0")
    approval(gateway, "workflow-builder").raise_for_status()
    saved = gateway.get(API + "/servers/" + server["id"]).json()
    assert saved["version"] == "1.0.0"
    assert saved["upgrade"].get("workflowSteps") == [
        {"id": "org.words/format", "input": "string", "output": "string"}
    ]


async def test_restored_workflow_reviews_and_runs_its_original_typed_graph(
    gateway, mount
):
    install_pair(gateway, mount)
    first = publish(gateway, node(prefix="Original "))
    edit = {"server_id": first["id"], "revision": first["command"]}
    changed = gateway.post(
        API + "/preview",
        json={
            "edit": edit,
            "input": {"title": "Changed", "nodes": [node(prefix="Changed ")]},
        },
    ).json()
    second = gateway.post(
        API + "/commit", json={"preview_id": changed["preview_id"]}
    ).json()
    restore = gateway.post(
        API + "/preview",
        json={
            "edit": {
                **edit,
                "revision": second["revision"],
                "restore": first["command"],
            },
            "input": {},
        },
    )
    restore.raise_for_status()
    plan = restore.json()
    assert plan.get("workflow") == [
        {**node(prefix="Original "), "input": "string", "output": "string"}
    ]
    gateway.post(
        API + "/commit", json={"preview_id": plan["preview_id"]}
    ).raise_for_status()
    async with stock_session(
        gateway.get("/api/servers/" + first["id"]).json()
    ) as client:
        result = await client.call_tool("run_workflow", {"text": "fixture"})
        assert result.content[0].text == "Original fixture"

    mount("text-formatter", "python")
    approval(gateway, "formatters").raise_for_status()
    denied = gateway.post("/api/servers/" + first["id"] + "/enable")
    assert denied.status_code == 409, denied.text
    assert denied.json()["detail"] == "Missing pinned dependencies: org.words/formatters"


def test_rollback_reports_an_unavailable_pinned_workflow_provider(gateway, mount):
    install_pair(gateway, mount)
    first = publish(gateway, node())
    mount("text-formatter", "python")
    approval(gateway, "formatters").raise_for_status()
    edit = {"server_id": first["id"], "revision": first["command"]}
    upgraded = gateway.post(
        API + "/preview",
        json={
            "edit": {**edit, "upgrade": True},
            "input": {"title": "Updated", "nodes": [node()]},
        },
    ).json()
    second = gateway.post(
        API + "/commit", json={"preview_id": upgraded["preview_id"]}
    ).json()
    restore = gateway.post(
        API + "/preview",
        json={
            "edit": {
                **edit,
                "revision": second["revision"],
                "restore": first["command"],
            },
            "input": {},
        },
    )
    assert restore.status_code == 409, restore.text
    assert (
        gateway.get("/api/servers/" + first["id"]).json()["command"]
        == second["revision"]
    )


def test_failed_upgrade_keeps_candidate_when_workflow_checkpoint_lost_approval(
    gateway, mount, monkeypatch
):
    import time

    from test_publication_upgrade import enabled

    install_pair(gateway, mount)
    first = publish(gateway, node())
    edit = {"server_id": first["id"], "revision": first["command"]}
    with enabled(gateway, edit) as (path, _):
        mount("text-formatter", "python")
        approval(gateway, "formatters").raise_for_status()
        plan = gateway.post(
            API + "/preview",
            json={"edit": {**edit, "upgrade": True}, "input": {"title": "V2", "nodes": [node()]}},
        )
        plan.raise_for_status()

        def unavailable_port(host, port):
            raise OSError("port unavailable")

        monkeypatch.setattr("app.supervisor.ports.listen", unavailable_port)
        result = gateway.post(API + "/commit", json={"preview_id": plan.json()["preview_id"]})
        result.raise_for_status()
        deadline = time.monotonic() + 30
        while (server := gateway.get(path).json())["state"] != "failed":
            assert time.monotonic() < deadline, server["state"]
            time.sleep(0.1)
        assert "no free port" in server["last_error"]
        assert server["command"] == result.json()["revision"]


async def test_workflow_with_separately_approved_skill_pack(
    gateway, mount, projects, tmp_path
):
    install_pair(gateway, mount)
    example = SDK / "examples/shift-checklist"
    manifest = json.loads((example / "manifest.json").read_text())
    manifest["requires"] = {"org.flows/workflow-builder": "1.0.0"}
    manifest["contributes"][0].update(
        target="org.flows/workflow-builder", tools=["run_workflow"]
    )
    source = tmp_path / "checklist.json"
    source.write_text(json.dumps(manifest))
    path = tmp_path / "plugins/org.shift/checklist.json"
    path.parent.mkdir()
    path.write_bytes(
        subprocess.check_output(
            [
                projects / "typescript/node_modules/.bin/mcpe-recipe",
                "pack-skills",
                source,
                example / "guide.md",
            ]
        )
    )
    approval(gateway, "checklist").raise_for_status()

    async with stock_session(publish(gateway, node())) as client:
        guide = await client.read_resource("skill://shift-checklist/SKILL.md")
        assert "run_workflow" in guide.contents[0].text
        result = await client.call_tool("run_workflow", {"text": "  sample  "})
        assert result.content[0].text == "Reviewed sample"
        gateway.delete(PLUGINS + "/org.shift/checklist/approval").raise_for_status()
        result = await client.call_tool("run_workflow", {"text": "  next  "})
        assert result.content[0].text == "Reviewed next"
