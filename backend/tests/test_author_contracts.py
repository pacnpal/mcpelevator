"""Independent package authors use a declared contract in the workflow composer."""

import json
import subprocess

import pytest
import test_workflow_builder as workflows
from test_workflow_builder import PLUGINS, SDK, approval, stock_session

projects = workflows.projects
mount = workflows.mount
gateway = workflows.gateway
named_owners = workflows.named_owners


def test_operator_can_review_a_packaged_contract(gateway, mount):
    mount("headline-contract", "python")
    packages = gateway.get(PLUGINS).json()
    assert [p["name"] for p in packages] == ["headlines"]


def test_another_namespace_cannot_approve_a_contract_as_its_own(gateway, mount):
    mount("headline-contract", "python", id="org.someone")
    assert approval(gateway, "headlines").status_code == 409


def install_desk(gateway, mount, consumer="python"):
    for project, language, name in [
        ("headline-contract", "python", "headlines"),
        (
            "headline-style",
            "python" if consumer == "typescript" else "typescript",
            "style",
        ),
        ("headline-desk", consumer, "headline-desk"),
    ]:
        mount(project, language)
        approval(gateway, name).raise_for_status()


def test_editor_lists_only_granted_implementations_of_the_consumed_contract(
    gateway, mount
):
    install_desk(gateway, mount)
    [desk] = gateway.get("/api/blueprints?publishable=true").json()
    assert desk["workflowSteps"] == [
        {
            "id": "org.news/sentence",
            "contract": "org.editors/headline@1",
            "method": "caption",
            "input": "string",
            "output": "string",
            "configuration": {
                "type": "object",
                "properties": {"edition": {"type": "string"}},
                "required": [],
            },
        }
    ]


DESK = "/api/blueprints/org.press/headline-desk"


def preview_desk(gateway, **kwargs):
    return gateway.post(
        DESK + "/preview",
        json={
            "input": {
                "title": "News desk",
                "nodes": [
                    {
                        "id": "caption",
                        "source": "",
                        "step": "org.news/sentence",
                        "prefix": "",
                    }
                ],
            }
        },
        **kwargs,
    )


def published(gateway, plan):
    receipt = (
        gateway.post(DESK + "/commit", json={"preview_id": plan["preview_id"]})
        .raise_for_status()
        .json()
    )
    return gateway.get("/api/servers/" + receipt["id"]).raise_for_status().json()


async def test_published_operation_receives_the_contracts_named_input(gateway, mount):
    install_desk(gateway, mount)
    plan = preview_desk(gateway).raise_for_status().json()
    server = published(gateway, plan)
    async with stock_session(server) as client:
        result = await client.call_tool("run_workflow", {"text": "  morning edition "})
    assert not result.is_error and result.content[0].text == "Morning edition"


def test_external_consumer_discovers_providers_by_contract_and_method(gateway, mount):
    install_desk(gateway, mount)
    response = gateway.post(
        DESK + "/preview", json={"input": {"title": "Auto", "nodes": []}}
    )
    assert response.status_code == 200, response.text
    assert [row["step"] for row in response.json()["workflow"]] == ["org.news/sentence"]


async def test_typescript_consumer_can_select_a_contract_implementation(gateway, mount):
    install_desk(gateway, mount, consumer="typescript")
    result = gateway.post(
        DESK + "/preview", json={"input": {"title": "Desk", "nodes": []}}
    )
    assert result.status_code == 200, result.text
    assert [row["step"] for row in result.json()["workflow"]] == ["org.news/sentence"]
    server = published(gateway, result.json())
    async with stock_session(server) as client:
        answer = await client.call_tool("run_workflow", {"text": "late edition"})
    assert not answer.is_error and answer.content[0].text == "Late edition"


def test_approval_identifies_an_unimplemented_contract_method(gateway, mount):
    mount("headline-contract", "python")
    approval(gateway, "headlines").raise_for_status()
    mount(
        "headline-style",
        "typescript",
        contributes=[
            {"point": "org.editors/headline@1", "id": "sentence", "method": "publish"}
        ],
    )
    response = approval(gateway, "style")
    assert response.status_code == 409
    assert "org.editors/headline@1" in response.text and "publish" in response.text


def test_two_packages_cannot_declare_the_same_versioned_contract(gateway, mount):
    mount("headline-contract", "python")
    approval(gateway, "headlines").raise_for_status()
    mount("headline-contract", "python", name="second")
    response = approval(gateway, "second")
    assert response.status_code == 409 and "org.editors/headline@1" in response.text


def test_only_the_owners_scoped_client_can_use_the_published_operation(
    gateway, mount, named_owners
):
    from conftest import mint_token
    from test_publication_upgrade import enabled

    ada, bea = named_owners
    gateway.headers.update({"Authorization": "Bearer " + mint_token("control")})
    install_desk(gateway, mount)
    plan = preview_desk(gateway, headers=ada).raise_for_status().json()
    receipt = {"preview_id": plan["preview_id"]}
    assert gateway.post(DESK + "/commit", headers=bea, json=receipt).status_code == 404
    owned = (
        gateway.post(DESK + "/commit", headers=ada, json=receipt)
        .raise_for_status()
        .json()
    )
    other = preview_desk(gateway, headers=bea).raise_for_status().json()
    sibling = gateway.post(
        DESK + "/commit", headers=bea, json={"preview_id": other["preview_id"]}
    ).json()

    def token(owner, server):
        result = gateway.post(
            "/api/tokens", headers=owner, json={"scope": server["id"], "name": "Reader"}
        )
        return {"Authorization": "Bearer " + result.raise_for_status().json()["token"]}

    route = "/s/" + owned["slug"] + "/mcp"
    assert gateway.post(route, headers=token(bea, sibling), json={}).status_code == 403
    with enabled(
        gateway, {"server_id": owned["id"], "revision": owned["revision"]}, headers=ada
    ):
        answer = gateway.portal.call(call_direct, route, token(ada, owned))
        assert not answer.is_error and answer.content[0].text == "Evening edition"


async def call_direct(route, credential):
    import httpx2
    from app.main import app
    from conftest import LOOPBACK
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with (
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={**LOOPBACK, **credential}
        ) as http,
        streamable_http_client("http://test" + route, http_client=http) as (
            read,
            write,
        ),
        ClientSession(read, write) as client,
    ):
        await client.initialize()
        return await client.call_tool("run_workflow", {"text": "evening edition"})


async def test_a_reapproved_descriptor_cannot_rebind_an_existing_server(gateway, mount):
    install_desk(gateway, mount)
    plan = preview_desk(gateway).raise_for_status().json()
    server = published(gateway, plan)
    async with stock_session(server) as client:
        first = await client.call_tool("run_workflow", {"text": "daily"})
        assert not first.is_error
        descriptor = json.loads(
            (SDK / "examples/headline-contract/manifest.json").read_text()
        )["contracts"][0]
        descriptor["methods"]["caption"]["response"]["type"] = "boolean"
        mount("headline-contract", "python", contracts=[descriptor])
        approval(gateway, "headlines").raise_for_status()
        response = await client.call_tool("run_workflow", {"text": "daily"})
        assert response.is_error and "approval changed" in response.content[0].text


@pytest.mark.parametrize(
    ("language", "field"),
    [("python", '"count": int'), ("typescript", "count: number;")],
)
def test_installed_generator_types_a_numeric_operation_input(projects, language, field):

    project = projects / language
    descriptor = project / "count.json"
    descriptor.write_text(
        json.dumps(
            {
                "title": "Count",
                "type": "object",
                "required": ["count"],
                "properties": {"count": {"type": "integer"}},
                "additionalProperties": False,
            }
        )
    )
    cli = (
        "env/bin/mcpe-recipe"
        if language == "python"
        else "node_modules/.bin/mcpe-recipe"
    )
    result = subprocess.run(
        [project / cli, "bindings", "org.news", "--descriptor", descriptor],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert field in result.stdout


async def test_an_independent_second_point_can_publish_an_integer_result(
    gateway, mount
):

    def manifest(project):
        return json.loads((SDK / "examples" / project / "manifest.json").read_text())

    descriptor = manifest("headline-contract")["contracts"][0]
    descriptor["contract"] = "org.editors/word-count@2"
    descriptor["methods"] = {"count": descriptor["methods"]["caption"]}
    descriptor["methods"]["count"]["response"] = {"type": "integer"}
    mount("headline-contract", "python", contracts=[descriptor])
    approval(gateway, "headlines").raise_for_status()
    mount(
        "text-formatter",
        "python",
        id="org.news",
        name="style",
        requires={"org.editors/headlines": "1.0.0"},
        contributes=[
            {"point": "org.editors/word-count@2", "id": "count", "method": "count"}
        ],
        author='def invoke(step, inputs): return len(inputs["headline"].split())',
    )
    approval(gateway, "style").raise_for_status()
    consumer = manifest("headline-desk")["contributes"][0]
    consumer["uses"] = ["org.editors/word-count@2"]
    mount(
        "headline-desk",
        "typescript",
        contributes=[consumer],
        requests=["server.publish", "workflow.invoke:org.news/count"],
    )
    approval(gateway, "headline-desk").raise_for_status()
    plan = (
        gateway.post(
            DESK + "/preview",
            json={
                "input": {
                    "title": "Words",
                    "nodes": [
                        {
                            "id": "length",
                            "source": "",
                            "step": "org.news/count",
                            "prefix": "",
                        }
                    ],
                }
            },
        )
        .raise_for_status()
        .json()
    )
    assert plan["workflow"][0]["output"] == "integer"
    server = published(gateway, plan)
    async with stock_session(server) as client:
        result = await client.call_tool("run_workflow", {"text": "The morning edition"})
    assert not result.is_error and result.content[0].text == "3"


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("python", ('"headline": str', "HeadlineResult = str")),
        ("typescript", ("headline: string;", "export type HeadlineResult = string;")),
    ],
)
def test_installed_generators_read_the_demo_operation(projects, language, expected):

    cli = (
        "env/bin/mcpe-recipe"
        if language == "python"
        else "node_modules/.bin/mcpe-recipe"
    )
    result = subprocess.run(
        [
            projects / language / cli,
            "bindings",
            "org.news",
            "--descriptor",
            SDK / "examples/headline-contract/manifest.json",
            "--operation",
            "org.editors/headline@1#caption",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert all(part in result.stdout for part in expected)


async def test_reviewed_configuration_is_used_by_the_published_provider(gateway, mount):
    install_desk(gateway, mount)
    node = {
        "id": "caption",
        "step": "org.news/sentence",
        "source": "",
        "prefix": "",
        "config": {"edition": "Late"},
    }
    result = gateway.post(
        DESK + "/preview", json={"input": {"title": "Late desk", "nodes": [node]}}
    )
    assert result.status_code == 200, result.text
    plan = result.json()
    assert plan["workflow"][0]["config"] == {"edition": "Late"}
    server = published(gateway, plan)
    saved = gateway.get(DESK + "/servers/" + server["id"]).raise_for_status().json()
    assert saved["input"]["nodes"] == [node]
    async with stock_session(server) as client:
        answer = await client.call_tool("run_workflow", {"text": "breaking news"})
    assert not answer.is_error and answer.content[0].text == "Late: Breaking news"


def test_reopening_a_published_default_names_the_removed_implementation(gateway, mount):
    install_desk(gateway, mount)
    plan = (
        gateway.post(DESK + "/preview", json={"input": {"title": "Desk", "nodes": []}})
        .raise_for_status()
        .json()
    )
    receipt = (
        gateway.post(DESK + "/commit", json={"preview_id": plan["preview_id"]})
        .raise_for_status()
        .json()
    )
    gateway.delete(PLUGINS + "/org.news/style/approval").raise_for_status()
    saved = gateway.get(DESK + "/servers/" + receipt["id"]).raise_for_status().json()
    assert saved.get("unavailable_steps") == ["org.news/sentence"]


def test_custom_step_refuses_legacy_prefix_instead_of_dropping_it(gateway, mount):
    install_desk(gateway, mount)
    node = {
        "id": "caption",
        "step": "org.news/sentence",
        "source": "",
        "prefix": "Edited ",
    }
    response = gateway.post(
        DESK + "/preview", json={"input": {"title": "Desk", "nodes": [node]}}
    )
    assert response.status_code == 422 and "org.news/sentence" in response.text


def test_preview_enforces_the_selected_implementations_closed_configuration(
    gateway, mount
):
    install_desk(gateway, mount)
    contribution = json.loads(
        (SDK / "examples/headline-style/manifest.json").read_text()
    )["contributes"][0]
    contribution["configuration"]["additionalProperties"] = False
    mount("headline-style", "typescript", contributes=[contribution])
    approval(gateway, "style").raise_for_status()
    node = {
        "id": "caption",
        "step": "org.news/sentence",
        "source": "",
        "prefix": "",
        "config": {"edition": True},
    }
    response = gateway.post(
        DESK + "/preview", json={"input": {"title": "Desk", "nodes": [node]}}
    )
    assert response.status_code == 422
    assert response.json()["detail"] == {"field": "edition", "code": "expected_string"}


@pytest.mark.parametrize("language", ["python", "typescript"])
def test_operation_generator_refuses_to_widen_a_constrained_response(
    projects, language
):
    project = projects / language
    descriptor = json.loads(
        (SDK / "examples/headline-contract/manifest.json").read_text()
    )["contracts"][0]
    descriptor["methods"]["caption"]["response"]["enum"] = ["Morning", "Late"]
    path = project / "narrow.json"
    path.write_text(json.dumps(descriptor))
    cli = (
        "env/bin/mcpe-recipe"
        if language == "python"
        else "node_modules/.bin/mcpe-recipe"
    )
    generated = subprocess.run(
        [
            project / cli,
            "bindings",
            "org.news",
            "--descriptor",
            path,
            "--operation",
            "org.editors/headline@1#caption",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert generated.returncode and not generated.stdout


def test_consumer_without_workflow_editor_discovers_and_reopens_its_step(
    gateway, mount
):
    install_desk(gateway, mount)
    blueprint = json.loads((SDK / "examples/headline-desk/manifest.json").read_text())[
        "contributes"
    ][0]
    del blueprint["editor"]
    mount("headline-desk", "python", contributes=[blueprint])
    approval(gateway, "headline-desk").raise_for_status()
    plan = gateway.post(
        DESK + "/preview", json={"input": {"title": "Desk", "nodes": []}}
    )
    assert plan.status_code == 200, plan.text
    server = published(gateway, plan.json())
    saved = gateway.get(DESK + "/servers/" + server["id"]).raise_for_status().json()
    assert saved["unavailable_steps"] == [] and "workflowSteps" not in saved


def test_operator_can_approve_a_data_only_contract_but_not_an_empty_package(
    gateway, tmp_path
):
    data = json.loads((SDK / "examples/headline-contract/manifest.json").read_text())
    root = tmp_path / "plugins" / data["id"]
    root.mkdir(parents=True)
    data["contributes"] = []
    (root / "headlines.json").write_text(json.dumps(data))
    (root / "empty.json").write_text(
        json.dumps({**data, "name": "empty", "contracts": []})
    )
    assert [p["name"] for p in gateway.get(PLUGINS).json()] == ["headlines"]
    approval(gateway, "headlines").raise_for_status()
    assert gateway.get("/api/blueprints").json() == []
