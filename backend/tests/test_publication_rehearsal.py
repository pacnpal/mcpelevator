"""Publication gates observed through the owner API and synthetic MCP wire."""

from uuid import uuid4

import pytest
from test_publication_upgrade import publish
from test_runbook_publication import API, commit, inputs, preview
from test_saved_playground import gateway as wire_gateway, mcp_bridge

pytest_plugins = ("test_runbook_publication",)


@pytest.fixture
def active(gateway, approved):
    receipt = publish(gateway)
    path = "/api/servers/" + receipt["server_id"]
    gateway.patch(path, json={"auth_provider": "none"}).raise_for_status()
    gateway.post(path + "/enable").raise_for_status()
    return receipt, gateway.get(path).json()


def save_case(client, server, *, required=True, units="mm", case_id=None, **extra):
    path = f"/api/servers/{server['id']}/playground/cases/{case_id or uuid4()}"
    response = client.put(
        path,
        json={
            "label": "Measurement units",
            "tool_name": "search_runbooks",
            "arguments": {"query": "sample"},
            "assertions": [{"pointer": "/content/0/text", "equals": units}],
            "required_for_publication": required,
            **extra,
        },
    )
    assert response.status_code == 200, response.text
    return path


@pytest.fixture
def units_wire(monkeypatch):
    async def result(params):
        return {"content": [{"type": "text", "text": "cm"}]}

    mcp_bridge(
        monkeypatch,
        result,
        tools=[{"name": "search_runbooks", "inputSchema": {"type": "object"}}],
    )


def test_required_wrong_units_prevent_publication(gateway, active, units_wire):
    binding, server = active
    with wire_gateway(server) as client:
        path = save_case(client, server)
        assert client.post(path + "/run").json()["failure"] == "assertion"
    candidate = preview(gateway, edit=binding).raise_for_status().json()
    response = commit(gateway, candidate)
    assert response.status_code == 409, response.text
    assert (
        gateway.get(API + "/servers/" + server["id"]).json()["revision"]
        == binding["revision"]
    )


def fixture_path(plan):
    return API + "/previews/" + plan["preview_id"] + "/fixture"


def test_owner_can_stage_exact_candidate_without_switching_active(gateway, active):
    binding, server = active
    candidate = preview(gateway, edit=binding, input=inputs(body="centimetres")).json()
    response = gateway.post(fixture_path(candidate))
    assert response.status_code == 200, response.text
    fixture = response.json()
    assert fixture["id"] != server["id"]
    assert gateway.get(API + "/servers/" + fixture["id"]).json()["input"] == inputs(
        body="centimetres"
    )
    assert gateway.post(fixture_path(candidate)).json() == fixture
    assert (
        gateway.get(API + "/servers/" + server["id"]).json()["revision"]
        == binding["revision"]
    )


def stage_running(gateway, candidate):
    fixture = gateway.post(fixture_path(candidate)).raise_for_status().json()
    path = "/api/servers/" + fixture["id"]
    gateway.patch(path, json={"auth_provider": "none"}).raise_for_status()
    gateway.post(path + "/enable").raise_for_status()
    return gateway.get(path).raise_for_status().json()


def rehearse(client, path, candidate, **params):
    return client.post(
        path + "/run", params={"preview_id": candidate["preview_id"], **params}
    )


def test_passing_candidate_rehearsal_unlocks_only_that_preview(
    gateway, active, units_wire
):
    binding, server = active
    with wire_gateway(server) as client:
        path = save_case(client, server, units="cm")
    candidate = preview(gateway, edit=binding, input=inputs(body="cm")).json()
    other = preview(gateway, edit=binding, input=inputs(body="mm")).json()
    fixture = stage_running(gateway, candidate)
    with wire_gateway(fixture) as client:
        run = rehearse(client, path, candidate)
        assert run.status_code == 200, run.text
        assert (run.json()["status"], run.json()["target"]["server_id"]) == (
            "passed",
            fixture["id"],
        )
    assert commit(gateway, other).status_code == 409
    assert commit(gateway, candidate).status_code == 200


def test_reviewed_expectation_change_needs_a_fresh_pass(gateway, active, units_wire):
    binding, server = active
    candidate = preview(gateway, edit=binding).json()
    fixture = stage_running(gateway, candidate)
    with wire_gateway(server) as client:
        path = save_case(client, server, units="cm")
    with wire_gateway(fixture) as client:
        assert rehearse(client, path, candidate).json()["status"] == "passed"
    with wire_gateway(server) as client:
        save_case(client, server, case_id=path.split("/")[-1], units="mm")
    assert commit(gateway, candidate).status_code == 409
    with wire_gateway(fixture) as client:
        assert rehearse(client, path, candidate).json()["failure"] == "assertion"
    with wire_gateway(server) as client:
        save_case(client, server, case_id=path.split("/")[-1], units="cm")
    assert commit(gateway, candidate).status_code == 409
    with wire_gateway(fixture) as client:
        assert rehearse(client, path, candidate).json()["status"] == "passed"
    assert commit(gateway, candidate).status_code == 200


def test_required_group_cannot_be_satisfied_by_a_direct_pass(
    gateway, active, units_wire
):
    binding, server = active
    candidate = preview(gateway, edit=binding).json()
    fixture = stage_running(gateway, candidate)
    with wire_gateway(server) as client:
        path = save_case(client, server, units="cm", publication_group="lab")
    with wire_gateway(fixture) as client:
        assert rehearse(client, path, candidate).json()["status"] == "passed"
    assert commit(gateway, candidate).status_code == 409


def test_failed_exploratory_case_does_not_block_publication(
    gateway, active, units_wire
):
    binding, server = active
    candidate = preview(gateway, edit=binding).json()
    fixture = stage_running(gateway, candidate)
    with wire_gateway(server) as client:
        path = save_case(client, server, required=False)
    with wire_gateway(fixture) as client:
        assert rehearse(client, path, candidate).json()["failure"] == "assertion"
    assert commit(gateway, candidate).status_code == 200


def test_rehearsing_another_candidate_preserves_first_candidates_pass(
    gateway, active, units_wire
):
    binding, server = active
    first = preview(gateway, edit=binding, input=inputs(body="first")).json()
    other = preview(gateway, edit=binding, input=inputs(body="other")).json()
    with wire_gateway(server) as client:
        path = save_case(client, server, units="cm")
    for candidate in (first, other):
        with wire_gateway(stage_running(gateway, candidate)) as client:
            assert rehearse(client, path, candidate).json()["status"] == "passed"
    assert commit(gateway, first).status_code == 200


def test_only_reviewing_owner_can_stage_the_fixture(gateway, approved, owners):
    ada, bea = owners
    first = publish(gateway, headers=ada)
    candidate = preview(gateway, headers=ada, edit=first).raise_for_status().json()
    assert gateway.post(fixture_path(candidate), headers=bea).status_code == 404
    fixture = (
        gateway.post(fixture_path(candidate), headers=ada).raise_for_status().json()
    )
    assert gateway.get("/api/servers/" + fixture["id"], headers=bea).status_code == 404


def test_renamed_saved_server_route_needs_review_before_publish(
    gateway, active, units_wire
):
    binding, server = active
    candidate = preview(gateway, edit=binding).json()
    with wire_gateway(server) as client:
        path = save_case(client, server, units="cm")
    with wire_gateway(stage_running(gateway, candidate)) as client:
        assert rehearse(client, path, candidate).json()["status"] == "passed"
    gateway.patch(
        "/api/servers/" + server["id"], json={"slug": "changed-route"}
    ).raise_for_status()
    assert commit(gateway, candidate).status_code == 409


def test_a_new_wrong_result_invalidates_the_same_previews_earlier_pass(
    gateway, active, units_wire, monkeypatch
):
    binding, server = active
    candidate = preview(gateway, edit=binding).json()
    with wire_gateway(server) as client:
        path = save_case(client, server, units="cm")
    with wire_gateway(stage_running(gateway, candidate)) as client:
        assert rehearse(client, path, candidate).json()["status"] == "passed"

        async def wrong(_):
            return {"content": [{"type": "text", "text": "mm"}]}

        mcp_bridge(
            monkeypatch,
            wrong,
            tools=[{"name": "search_runbooks", "inputSchema": {"type": "object"}}],
        )
        assert rehearse(client, path, candidate).json()["failure"] == "assertion"
    assert commit(gateway, candidate).status_code == 409


def test_control_mcp_commit_observes_the_same_required_case(
    control_enabled, gateway, active, units_wire
):
    from conftest import mint_token
    from test_control_mcp import _call

    binding, server = active
    with wire_gateway(server) as client:
        save_case(client, server)
    admin = {"Authorization": "Bearer " + mint_token("control")}
    candidate = preview(gateway, headers=admin, edit=binding).raise_for_status().json()
    error, reason = _call(
        gateway,
        "commit_blueprint",
        {
            "namespace": "org.mcpelevator",
            "name": "runbook-studio",
            "preview_id": candidate["preview_id"],
        },
        admin,
    )
    assert error and "Required case" in reason
