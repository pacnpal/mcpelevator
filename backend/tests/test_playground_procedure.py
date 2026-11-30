"""Publish through the control API using independently packed notebook and lab workers."""

import pytest
import test_workflow_builder as workflows

projects = workflows.projects
mount = workflows.mount
gateway = workflows.gateway
owners = workflows.named_owners

PACKAGE = "org.mcpelevator/notebook-procedure"
API = "/api/blueprints/" + PACKAGE
PROVIDER = "org.mcpelevator/notebook-studio"


@pytest.fixture
def installed(gateway, mount):
    mount("notebook-studio", "python")
    workflows.approval(gateway, "notebook-studio").raise_for_status()
    mount("text-formatter", "typescript")
    workflows.approval(gateway, "formatters").raise_for_status()
    mount("notebook-procedure", "python")
    workflows.approval(gateway, "notebook-procedure").raise_for_status()


def test_operator_can_discover_the_notebook_procedure(gateway, installed):
    [choice] = gateway.get("/api/blueprints?publishable=true").json()
    assert (choice["id"], choice["notebookProvider"], choice["workflowSteps"]) == (
        PACKAGE,
        PROVIDER,
        [{"id": "org.words/format", "input": "string", "output": "string"}],
    )


def project(gateway, headers=None):
    return (
        gateway.post(
            "/api/servers",
            headers=headers,
            json={
                "name": "Lab",
                "runner": "remote",
                "command": "http://127.0.0.1:9/mcp",
            },
        )
        .raise_for_status()
        .json()["id"]
    )


def preview(gateway, target, *, headers=None, steps=("org.words/format",)):
    return gateway.post(
        API + "/preview",
        headers=headers,
        json={
            "target": target,
            "input": {"title": "Summary", "steps": [{"step": step} for step in steps]},
        },
    )


def test_preview_shows_the_workspace_and_the_reviewed_output_binding(
    gateway, installed
):
    target = project(gateway)
    plan = preview(gateway, target).raise_for_status().json()
    assert plan.get("procedure") == {
        "workspace": {"id": target, "name": "Lab", "provider": PROVIDER},
        "inputs": {
            "text": "string",
            "document": "string",
            "execution_target": "string",
            "cell": "string",
        },
        "output": {"source": "step-1", "field": "replacement"},
        "view": "notebook-edit-review",
        "grants": [
            "server.name",
            "server.publish",
            "workflow.invoke:org.words/format",
            "workspace.change",
        ],
    }
    assert plan["tools"] == ["prepare_replacement"]
    assert "SKILL.md" in plan["skills"][0]["files"]
    assert plan["workflow"][0]["source"] == ""


def test_playground_can_try_a_step_without_publishing_its_input(gateway, installed):
    target = project(gateway)
    trial = gateway.post(
        API + "/try-step",
        json={
            "target": target,
            "step": "org.words/format",
            "value": "  private results  ",
        },
    )
    assert trial.status_code == 200, trial.text
    assert trial.json() == {
        "value": "private results",
        "selection": {"step": "org.words/format"},
    }
    assert trial.headers["cache-control"] == "no-store"


def test_transferable_blueprint_contains_only_authored_title_and_selected_steps(
    gateway, installed
):
    target = project(gateway)
    seed = (
        gateway.post(
            API + "/try-step",
            json={
                "target": target,
                "step": "org.words/format",
                "value": "  private output and conversation  ",
            },
        )
        .raise_for_status()
        .json()
    )
    plan = (
        gateway.post(
            API + "/preview",
            json={
                "target": target,
                "input": {"title": "Summary", "steps": [seed["selection"]]},
            },
        )
        .raise_for_status()
        .json()
    )
    assert plan.get("template") == {
        "blueprint": PACKAGE,
        "input": {"title": "Summary", "steps": [{"step": "org.words/format"}]},
    }
    for private_field in ("output", "conversation", "credentials"):
        rejected = gateway.post(
            API + "/preview",
            json={
                "target": target,
                "input": {
                    "title": "Summary",
                    "steps": [{"step": "org.words/format", private_field: "private"}],
                },
            },
        )
        assert rejected.status_code == 422


def commit(gateway, plan, headers=None):
    return (
        gateway.post(
            API + "/commit", headers=headers, json={"preview_id": plan["preview_id"]}
        )
        .raise_for_status()
        .json()
    )


async def test_published_tool_prepares_a_typed_request_for_protected_review(
    gateway, installed
):
    target = project(gateway)
    server = commit(gateway, preview(gateway, target).raise_for_status().json())
    detail = gateway.get("/api/servers/" + server["id"]).raise_for_status().json()
    async with workflows.stock_session(detail) as client:
        result = await client.call_tool(
            "prepare_replacement",
            {
                "text": "  mean(samples) ",
                "document": "north",
                "execution_target": "kernel-1",
                "cell": "summary",
            },
        )
    assert not result.is_error, result.content
    assert result.structured_content == {
        "review_path": f"/api/blueprints/procedures/{server['id']}/{server['revision']}/review",
        "edit": {
            "document": "north",
            "execution_target": "kernel-1",
            "cell": "summary",
            "replacement": "mean(samples)",
        },
    }


def test_colleague_rebinds_the_template_and_reviews_only_their_own_cell(
    gateway, installed, owners, tmp_path
):
    import sqlite3

    from test_notebook_edits import EDIT, EXAMPLE

    ada, bea = owners
    first, second = project(gateway, ada), project(gateway, bea)
    template = preview(gateway, first, headers=ada).json()["template"]
    for target, expected in ((first, 404), (second, 200)):
        response = gateway.post(
            API + "/preview",
            headers=bea,
            json={"input": template["input"], "target": target},
        )
        assert response.status_code == expected, response.text
    server = commit(gateway, response.json(), bea)
    path = tmp_path / "workspaces" / PROVIDER / second / "0" / "notebook.sqlite"
    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as native:
        native.executescript((EXAMPLE / "workspace.sql").read_text())
        native.execute(
            "UPDATE cells SET source='Bea original', revision='bea-1' WHERE document='north'"
        )
    review = f"/api/blueprints/procedures/{server['id']}/{server['revision']}/review"
    inspect = review.removesuffix("/review") + "/inspect"
    selection = {key: value for key, value in EDIT.items() if key != "replacement"}
    with sqlite3.connect(path) as native:
        native.execute("UPDATE desktop SET connected=0")
    assert gateway.post(inspect, headers=ada, json=selection).status_code == 404
    outdated = inspect.replace(f"/{server['revision']}/", "/outdated/")
    assert gateway.post(outdated, headers=bea, json=selection).status_code == 409
    observed = gateway.post(inspect, headers=bea, json=selection).raise_for_status().json()
    assert observed["server_id"] == second
    assert observed["native_target"]["application"] == "disconnected"
    assert "operation_id" not in observed
    with sqlite3.connect(path) as native:
        native.execute("UPDATE desktop SET connected=1")
    assert gateway.post(review, headers=ada, json=EDIT).status_code == 404
    response = gateway.post(review, headers=bea, json=EDIT)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert (plan["before"], plan["expected_revision"]) == ("Bea original", "bea-1")
    pending = gateway.get(
        "/api/blueprints/changes/" + plan["operation_id"], headers=bea
    ).json()
    assert (pending["server_id"], pending["status"]) == (second, "pending")


async def test_typescript_lab_pack_extends_only_the_selected_lab(
    gateway, installed, mount, owners
):
    ada, bea = owners
    # Installation and approval are operator actions.
    from conftest import mint_token

    admin = {"Authorization": "Bearer " + mint_token("control")}
    mount("lab-units", "typescript")
    row = next(
        p
        for p in gateway.get(workflows.PLUGINS, headers=admin).json()
        if p["name"] == "lab-units"
    )
    gateway.put(
        workflows.PLUGINS + "/org.lab/lab-units/approval",
        headers=admin,
        json={"digest": row["digest"], "grants": row["grants"]},
    ).raise_for_status()
    for owner, steps, expected, skills in (
        (
            ada,
            ("org.words/format", "org.lab/milliseconds"),
            "12 ms",
            {"notebook-review", "units-guide"},
        ),
        (bea, ("org.words/format",), "12", {"notebook-review"}),
    ):
        response = preview(gateway, project(gateway, owner), headers=owner, steps=steps)
        assert response.status_code == 200, response.text
        plan = response.json()
        assert {s["name"] for s in plan["skills"]} == skills
        assert plan["workflow"][-1]["source"] == ("step-1" if len(steps) > 1 else "")
        server = commit(gateway, plan, owner)
        detail = gateway.get("/api/servers/" + server["id"], headers=owner).json()
        async with workflows.stock_session(detail) as client:
            result = await client.call_tool(
                "prepare_replacement",
                {
                    "text": " 12 ",
                    "document": "north",
                    "execution_target": "kernel-1",
                    "cell": "summary",
                },
            )
        assert result.structured_content["edit"]["replacement"] == expected


async def test_promoted_input_name_reaches_the_published_tool_schema(
    gateway, installed
):
    plan = gateway.post(
        API + "/preview",
        json={
            "target": project(gateway),
            "input": {
                "title": "Review",
                "input_name": "sample",
                "steps": [{"step": "org.words/format"}],
            },
        },
    )
    assert plan.status_code == 200, plan.text
    server = commit(gateway, plan.json())
    detail = gateway.get("/api/servers/" + server["id"]).json()
    async with workflows.stock_session(detail) as client:
        [tool] = (await client.list_tools()).tools
        assert set(tool.input_schema["required"]) == {
            "sample",
            "document",
            "execution_target",
            "cell",
        }
        result = await client.call_tool(
            tool.name,
            {
                "sample": " 13 ",
                "document": "north",
                "execution_target": "kernel-1",
                "cell": "summary",
            },
        )
        assert result.structured_content["edit"]["replacement"] == "13"


def test_managed_procedure_runs_from_direct_mcp_to_reviewed_native_edit(
    gateway, installed, owners, tmp_path
):
    """Exercise the HTTP bridge and actual native editor when loopback is available."""
    import socket
    import sqlite3

    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from test_notebook_edits import EXAMPLE
    from test_research_shelf import data_token, enable

    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", 0))
        except PermissionError:
            pytest.skip("Sandbox denies bridge loopback bind")
    owner, _ = owners
    target = project(gateway, owner)
    path = tmp_path / "workspaces" / PROVIDER / target / "0" / "notebook.sqlite"
    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as native:
        native.executescript((EXAMPLE / "workspace.sql").read_text())
    server = commit(gateway, preview(gateway, target, headers=owner).json(), owner)
    auth = data_token(gateway, server["id"], owner)

    async def prepare():
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=workflows.app),
                headers={**workflows.LOOPBACK, **auth},
            ) as http,
            streamable_http_client(
                f"http://test/s/{server['slug']}/mcp", http_client=http
            ) as streams,
            ClientSession(*streams) as client,
        ):
            await client.initialize()
            result = await client.call_tool(
                "prepare_replacement",
                {
                    "text": " mean(samples) ",
                    "document": "north",
                    "execution_target": "kernel-1",
                    "cell": "summary",
                },
            )
            assert not result.is_error, result.content
            return result.structured_content

    publication = enable(gateway, server["id"], owner)
    try:
        proposal = gateway.portal.call(prepare)
        pending = (
            gateway.post(proposal["review_path"], headers=owner, json=proposal["edit"])
            .raise_for_status()
            .json()
        )
        with sqlite3.connect(path) as native:
            read = "SELECT source FROM cells WHERE document='north'"
            assert native.execute(read).fetchone() == ("sum(samples)",)
            gateway.post(
                f"/api/blueprints/{PROVIDER}/servers/{target}/changes/{pending['operation_id']}/apply",
                headers=owner,
            ).raise_for_status()
            assert native.execute(read).fetchone() == ("mean(samples)",)
    finally:
        gateway.post(publication + "/disable", headers=owner).raise_for_status()


def test_playground_passes_a_typed_intermediate_to_the_next_trial(gateway, mount):
    mount("notebook-studio", "python")
    workflows.approval(gateway, "notebook-studio").raise_for_status()
    mount(
        "text-formatter",
        "typescript",
        contributes=[
            {
                "point": "workflow.step@1",
                "id": "format",
                "input": "integer",
                "output": "string",
            }
        ],
        author="function invoke(step, input) { return typeof input.value + ': ' + input.value; }",
    )
    workflows.approval(gateway, "formatters").raise_for_status()
    mount("notebook-procedure", "python")
    workflows.approval(gateway, "notebook-procedure").raise_for_status()
    reply = gateway.post(
        API + "/try-step",
        json={"target": project(gateway), "step": "org.words/format", "value": 12},
    )
    assert reply.status_code == 200, reply.text
    assert reply.json()["value"] == "number: 12"
