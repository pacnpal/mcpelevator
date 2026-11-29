"""Rehearse a units change over actual supervised workflow and group transports."""

import time
from uuid import uuid4

import test_workflow_builder as workflows
from test_publication_upgrade import wait_state

projects = workflows.projects
gateway = workflows.gateway
mount = workflows.mount
API = workflows.API


def start(client, server):
    path = "/api/servers/" + server["id"]
    client.post(path + "/enable").raise_for_status()
    return wait_state(client, path, client.get(path).json()["command"])


def credential(client, scope):
    token = client.post(
        "/api/tokens", json={"scope": scope, "name": "Case"}
    ).raise_for_status()
    return {"X-MCPE-Verification-Token": token.json()["token"]}


def test_workflow_units_rehearsal_and_exact_rollback(gateway, mount):
    gateway.patch(
        "/api/settings", json={"default_auth_provider": "bearer"}
    ).raise_for_status()
    workflows.install_pair(gateway, mount)
    active = start(gateway, workflows.publish(gateway, workflows.node(prefix="mm ")))
    path = f"/api/servers/{active['id']}/playground/cases/{uuid4()}"
    group = "units"
    direct = credential(gateway, active["id"])

    def expect(units):
        gateway.put(
            path,
            headers=direct,
            json={
                "label": "Units",
                "tool_name": "run_workflow",
                "arguments": {"text": "42"},
                "assertions": [{"pointer": "/content/0/text", "equals": units}],
                "required_for_publication": True,
                "publication_group": group,
            },
        ).raise_for_status()

    def members(*servers):
        gateway.put(
            "/api/groups/" + group, json={"members": [s["id"] for s in servers]}
        ).raise_for_status()

    def run(headers, **params):
        until = time.monotonic() + 15
        while True:
            response = gateway.post(path + "/run", params=params, headers=headers)
            if (
                response.status_code != 409
                or "Selected group" not in response.text
                or time.monotonic() >= until
            ):
                assert response.status_code == 200, response.text
                return response.json()
            time.sleep(0.1)

    def stage(edit, fields):
        plan = (
            gateway.post(API + "/preview", json={"edit": edit, "input": fields})
            .raise_for_status()
            .json()
        )
        candidate = plan["preview_id"]
        fixture = start(
            gateway,
            gateway.post(API + "/previews/" + candidate + "/fixture")
            .raise_for_status()
            .json(),
        )
        members(active, fixture)
        return candidate, fixture

    def commit(candidate):
        return gateway.post(API + "/commit", json={"preview_id": candidate})

    first = {"server_id": active["id"], "revision": active["command"]}
    members(active)
    grouped = credential(gateway, "group:" + group)
    expect("mm 42")
    assert run(direct)["status"] == run(grouped, group=group)["status"] == "passed"
    candidate, fixture = stage(
        first, {"title": "Review", "nodes": [workflows.node(prefix="cm ")]}
    )
    assert (
        run(credential(gateway, fixture["id"]), preview_id=candidate)["failure"]
        == "assertion"
    )
    assert run(grouped, group=group, preview_id=candidate)["failure"] == "assertion"
    assert commit(candidate).status_code == 409
    assert run(direct)["status"] == "passed"
    expect("cm 42")
    result = run(grouped, group=group, preview_id=candidate)
    assert (result["status"], result["target"]["server_id"]) == (
        "passed",
        fixture["id"],
    )
    newer = commit(candidate).raise_for_status().json()["revision"]
    wait_state(gateway, "/api/servers/" + active["id"], newer)
    expect("mm 42")
    rollback, _ = stage({**first, "revision": newer, "restore": first["revision"]}, {})
    assert run(grouped, group=group, preview_id=rollback)["status"] == "passed"
    restored = commit(rollback).raise_for_status().json()["revision"]
    wait_state(gateway, "/api/servers/" + active["id"], restored)
    assert run(direct)["status"] == "passed"
    history = (
        gateway.get(API + "/servers/" + active["id"] + "/revisions")
        .raise_for_status()
        .json()
    )
    assert newer in [row["revision"] for row in history]
