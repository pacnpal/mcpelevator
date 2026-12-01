"""Drive the installed example through the operator's public gateway."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from app.config import get_settings
from app.main import app
from conftest import LOOPBACK
from fastapi.testclient import TestClient

SDK = Path(__file__).parents[1] / "sdk"
EXAMPLE = SDK / "examples/runbook-studio"
PACKAGE = "org.mcpelevator/runbook-studio"
API = "/api/blueprints/" + PACKAGE
PLUGINS = "/api/settings/plugins"


@pytest.fixture
def mounted(tmp_path, monkeypatch):
    monkeypatch.setattr("app.db._engine", None)
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    path = tmp_path / "plugins" / (PACKAGE + ".json")
    path.parent.mkdir(parents=True)
    with path.open("wb") as out:
        subprocess.run(
            [
                sys.executable,
                "-c",
                "from mcpe_recipe.cli import main; main()",
                "pack-blueprint",
                EXAMPLE / "manifest.json",
                EXAMPLE / "plugin.py",
            ],
            cwd=SDK,
            stdout=out,
            check=True,
        )
    return path


@pytest.fixture
def gateway(mounted):
    with TestClient(app, headers=LOOPBACK) as client:
        yield client


def test_operator_can_review_runbook_publication_grant(gateway, mounted):
    inventory = gateway.get(PLUGINS).json()
    assert [(row["name"], row["grants"]) for row in inventory] == [
        ("runbook-studio", ["server.publish"])
    ]


def approve(gateway, namespace="org.mcpelevator"):
    row = next(r for r in gateway.get(PLUGINS).json() if r["namespace"] == namespace)
    gateway.put(
        f"{PLUGINS}/{namespace}/{row['name']}/approval",
        json={"digest": row["digest"], "grants": row["grants"]},
    ).raise_for_status()


@pytest.fixture
def approved(gateway, mounted):
    approve(gateway)
    return mounted


def inputs(title="Operations", body="Page the duty engineer."):
    return {
        "title": title,
        "pages": [
            {"slug": "on-call", "body": body, "published": True},
            {"slug": "draft", "body": "Unpublished draft", "published": False},
        ],
    }


def preview(gateway, *, headers=None, **kwargs):
    return gateway.post(
        API + "/preview", json={"input": inputs(), **kwargs}, headers=headers
    )


def test_preview_offers_only_selected_client_capabilities(gateway, approved):
    response = preview(gateway)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert (plan["tools"], plan["resources"], plan["prompts"]) == (
        ["search_runbooks"],
        ["runbook://guides/on-call"],
        ["handoff"],
    )
    assert plan["preview_id"]


def commit(gateway, plan, headers=None):
    return gateway.post(
        API + "/commit", json={"preview_id": plan["preview_id"]}, headers=headers
    )


def test_list_reads_publication_packages_once_per_request(gateway, approved, monkeypatch):
    from app.plugins import mount

    reads = []
    read = mount.read_bytes

    def counted(path, limit):
        if path == approved:
            reads.append(path)
        return read(path, limit)

    monkeypatch.setattr(mount, "read_bytes", counted)
    gateway.post("/api/servers", json={
        "name": "Ordinary", "runner": "command", "command": "echo", "enabled": False,
    }).raise_for_status()
    reads.clear()
    gateway.get("/api/servers").raise_for_status()
    assert not reads

    for title in ("First", "Second"):
        plan = gateway.post(API + "/preview", json={"input": inputs(title)}).json()
        commit(gateway, plan).raise_for_status()
    for _ in range(2):
        reads.clear()
        listed = gateway.get("/api/servers").json()
        assert all(s["can_start"] for s in listed)
        assert len(reads) == 1


def test_commit_registers_one_reviewed_server_on_concurrent_retry(gateway, approved):
    from concurrent.futures import ThreadPoolExecutor

    plan = preview(gateway).json()
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: commit(gateway, plan), range(2))
    assert first.status_code == second.status_code == 200
    receipt = first.json()
    assert receipt == second.json()
    detail = gateway.get("/api/servers/" + receipt["id"]).json()
    assert (detail["command"], detail["enabled"], detail["auth_provider"]) == (
        plan["preview_id"],
        False,
        "bearer",
    )
    assert [row["id"] for row in gateway.get("/api/servers").json()] == [receipt["id"]]


@pytest.fixture
def owners(gateway):
    from conftest import mint_token

    admin = {"Authorization": "Bearer " + mint_token("control")}
    gateway.patch(
        "/api/settings", headers=admin, json={"control_plane_auth": "always"}
    ).raise_for_status()
    result = []
    for name in ("Ada", "Bea"):
        user = gateway.post(
            "/api/users",
            headers=admin,
            json={"name": name, "role": "member", "local_runners": False},
        ).json()
        token = gateway.post(
            f"/api/users/{user['id']}/credentials", headers=admin
        ).json()["token"]
        result.append({"Authorization": "Bearer " + token})
    return result


def test_other_owner_cannot_commit_reviewed_content(gateway, approved, owners):
    ada, bea = owners
    plan = preview(gateway, headers=ada).json()
    assert commit(gateway, plan, bea).status_code == 404
    assert commit(gateway, plan, ada).status_code == 200


@pytest.mark.parametrize("change", ["disable", "replace"])
def test_commit_requires_reviewed_package_and_grants(gateway, approved, change):
    plan = preview(gateway).json()
    if change == "disable":
        gateway.delete(f"{PLUGINS}/{PACKAGE}/approval").raise_for_status()
    else:
        approved.write_bytes(approved.read_bytes() + b"\n")
        approve(gateway)
    assert commit(gateway, plan).status_code == 409


def test_commit_at_original_expiry_is_refused(gateway, approved, monkeypatch):
    plan = preview(gateway).json()
    monkeypatch.setattr("app.plugins.publication.now", lambda: plan["expires_at"])
    assert commit(gateway, plan).status_code == 410


def test_owner_edit_rejects_stale_revision_and_hides_other_server(
    gateway, approved, owners
):
    ada, bea = owners
    first = commit(gateway, preview(gateway, headers=ada).json(), ada).json()
    edit = {"server_id": first["id"], "revision": first["revision"]}
    assert preview(gateway, headers=bea, edit=edit).status_code == 404
    left = preview(
        gateway, headers=ada, edit=edit, input=inputs(body="Use pager A")
    ).json()
    right = preview(
        gateway, headers=ada, edit=edit, input=inputs(body="Use pager B")
    ).json()
    updated = commit(gateway, left, ada).json()
    assert updated["id"] == first["id"] and updated["revision"] != first["revision"]
    assert commit(gateway, right, ada).status_code == 409
    assert (
        gateway.get("/api/servers/" + first["id"], headers=ada).json()["command"]
        == updated["revision"]
    )


async def inspect_runbook(route, headers, guide_digest=None):
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with (
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            headers={**LOOPBACK, **headers},
        ) as http,
        streamable_http_client("http://test" + route, http_client=http) as (
            read,
            write,
        ),
        ClientSession(read, write) as client,
    ):
        await client.initialize()
        result = await client.call_tool("search_runbooks", {"query": "pager"})
        page = await client.read_resource("runbook://guides/on-call")
        handoff = await client.get_prompt("handoff")
        guide = await client.read_resource("skill://handoff/SKILL.md")
        guide_text = guide.contents[0].text
        assert handoff.messages[0].content.text in guide_text
        if guide_digest is not None:
            import hashlib

            assert "sha256:" + hashlib.sha256(guide_text.encode()).hexdigest() == guide_digest
        return result, page.contents[0].text, handoff.messages[0].content.text


def test_stock_client_reads_each_owners_live_runbook(gateway, approved, owners):
    import time

    instances = []
    try:
        for owner, title in zip(owners, ["East", "West"]):
            plan = preview(
                gateway, headers=owner, input=inputs(title, title + " pager")
            ).json()
            receipt = commit(gateway, plan, owner).json()
            path = "/api/servers/" + receipt["id"]
            route = "/s/" + receipt["slug"] + "/mcp"
            token = gateway.post(
                "/api/tokens",
                headers=owner,
                json={"scope": receipt["id"], "name": "reader"},
            ).json()["token"]
            instances.append(
                (path, route, owner, {"Authorization": "Bearer " + token}, title)
            )
            gateway.post(path + "/enable", headers=owner).raise_for_status()
        for path, route, owner, credential, title in instances:
            until = time.monotonic() + 60
            while (detail := gateway.get(path, headers=owner).json())[
                "state"
            ] != "running":
                assert not detail["last_error"] and time.monotonic() < until, detail[
                    "last_error"
                ]
                time.sleep(0.15)
            catalog = gateway.get(path + "/library/skills", headers=owner)
            catalog.raise_for_status()
            entry, = catalog.json()["skills"]
            assert entry["uri"] == "skill://handoff/SKILL.md"
            file, = entry["resources"]
            result, page, handoff = gateway.portal.call(
                inspect_runbook, route, credential, file["digest"]
            )
            assert (
                not result.is_error
                and "runbook://guides/on-call" in result.content[0].text
            )
            assert page == title + " pager"
            assert title + " handoff" in handoff
        assert gateway.post(
            instances[0][1], headers=instances[1][3], json={}
        ).status_code in (401, 403)
    finally:
        for path, _, owner, _, _ in instances:
            gateway.post(path + "/disable", headers=owner)


@pytest.fixture
def control_enabled(monkeypatch):
    monkeypatch.setattr(get_settings(), "control_mcp", True)


def test_control_mcp_owner_previews_and_creates_from_same_receipt(
    control_enabled, gateway, approved, owners
):
    from test_control_mcp import _call

    args = {"namespace": "org.mcpelevator", "name": "runbook-studio"}
    ada, bea = owners
    error, plan = _call(gateway, "preview_blueprint", {**args, "input": inputs()}, ada)
    assert not error, plan
    payload = {**args, "preview_id": plan["preview_id"]}
    error, reason = _call(gateway, "commit_blueprint", payload, bea)
    assert error and "404" in reason
    error, receipt = _call(gateway, "commit_blueprint", payload, ada)
    assert not error and receipt == commit(gateway, plan, ada).json()


def test_add_server_catalog_omits_preview_only_packages(gateway, approved):

    manifest = json.loads(approved.read_text())
    manifest["contributes"] = [c for c in manifest["contributes"] if c["point"] == "server.blueprint@1"]
    manifest["id"] = "org.preview"
    manifest["requests"] = []
    path = approved.parents[1] / "org.preview" / approved.name
    path.parent.mkdir()
    path.write_text(json.dumps(manifest))
    approve(gateway, "org.preview")
    assert [
        b["id"] for b in gateway.get("/api/blueprints?publishable=true").json()
    ] == [PACKAGE]


def test_commit_rechecks_selected_service_resource(gateway, mounted):
    from conftest import create_server

    manifest = json.loads(mounted.read_text())
    manifest["requests"].append("server.name")
    mounted.write_text(json.dumps(manifest))
    approve(gateway)
    source = create_server(gateway, name="Bound source")
    plan = preview(gateway, target=source["id"]).json()
    gateway.delete("/api/servers/" + source["id"]).raise_for_status()
    assert commit(gateway, plan).status_code == 404


def test_server_settings_preserve_reviewed_revision(gateway, approved):
    receipt = commit(gateway, preview(gateway).json()).json()
    path = "/api/servers/" + receipt["id"]
    assert gateway.patch(path, json={"name": "Shift notes"}).status_code == 200
    assert gateway.patch(path, json={"command": "unreviewed"}).status_code == 400
    assert gateway.get(path).json()["command"] == receipt["revision"]


def test_preview_cannot_omit_a_published_asset(gateway, mounted):

    package = json.loads(mounted.read_text())
    from test_blueprints import author

    package["worker"]["source"] = author("""return {"result": {
        "title": "Example", "tools": [], "resources": [], "prompts": [],
        "publication": {"pages": {"guide://pages/extra": "Unreviewed"}, "messages": {}}
    }}""")
    mounted.write_text(json.dumps(package))
    approve(gateway)
    assert preview(gateway).status_code == 502


def test_owner_reopens_authored_input_including_unpublished_page(
    gateway, approved, owners
):
    ada, bea = owners
    receipt = commit(gateway, preview(gateway, headers=ada).json(), ada).json()
    path = API + "/servers/" + receipt["id"]
    assert gateway.get(path, headers=bea).status_code == 404
    response = gateway.get(path, headers=ada)
    assert response.status_code == 200
    assert response.json()["input"]["pages"][1]["body"] == "Unpublished draft"
    assert response.json()["revision"] == receipt["revision"]


def test_clone_directs_owner_to_create_from_blueprint(gateway, approved):
    receipt = commit(gateway, preview(gateway).json()).json()
    response = gateway.post(f"/api/servers/{receipt['id']}/clone", json={})
    assert response.status_code == 400
    assert response.json()["detail"] == "Create another published Server by previewing and committing its blueprint."


def test_publication_is_ineligible_for_mcpb_download(gateway, approved):
    receipt = commit(gateway, preview(gateway).json()).json()
    path = f"/api/servers/{receipt['id']}"
    detail = gateway.get(path).json()
    download = gateway.get(f"{path}/mcpb")
    assert (detail["mcpb_exportable"], download.status_code) == (False, 400)


def test_activity_records_each_committed_publication_revision_once(gateway, approved):
    plan = preview(gateway).json()
    first = commit(gateway, plan).json()
    sid = first["id"]
    edit = preview(gateway, edit={"server_id": sid, "revision": first["revision"]},
                   input=inputs(title="Updated operations")).json()
    commit(gateway, edit).raise_for_status()
    commit(gateway, edit).raise_for_status()
    history = gateway.get("/api/activity", params={"server_id": sid, "category": "config"}).json()
    assert [event["label"] for event in history["events"]] == ["Configuration saved"] * 2
