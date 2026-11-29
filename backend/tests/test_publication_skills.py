"""Review and consume skills from externally authored publication packages."""

import hashlib
import json
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from app.config import get_settings
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.skills import SkillsClientExtension
from mcp.shared.exceptions import MCPError
from skill_pack_sdk import EXAMPLE, skill_cli
from test_blueprints import approve as approve_package
from test_runbook_publication import (
    API,
    PACKAGE,
    approved,
    commit,
    gateway,
    inputs,
    mounted,
    preview,
)

GUIDE = "skill://handoff/SKILL.md"
PACK = "org.shift/checklist"


def test_owner_previews_handoff_skill(gateway, approved):
    response = preview(gateway)
    response.raise_for_status()
    (skill,) = response.json()["skills"]
    assert (skill["origin"], skill["grants"], skill["tools"], skill["change"]) == (
        PACKAGE,
        ["server.publish"],
        ["search_runbooks"],
        "added",
    )
    assert "Prepare the Operations handoff" in skill["files"]["SKILL.md"]


@asynccontextmanager
async def reader(receipt, *, skills=False):
    runtime = Path(__file__).parents[1] / "app/plugins/publication_runtime.py"
    transport = StdioTransport(
        command=sys.executable,
        args=[
            "-I",
            str(runtime),
            str(get_settings().resolved_db_path),
            receipt["id"],
            receipt["revision"],
        ],
    )
    async with Client(
        transport, extensions=[SkillsClientExtension()] if skills else []
    ) as client:
        yield client


async def test_ordinary_resource_client_reads_reviewed_guide(gateway, approved):
    plan = preview(gateway).json()
    receipt = commit(gateway, plan).json()
    async with reader(receipt) as client:
        (block,) = await client.read_resource(GUIDE)
        assert block.text == plan["skills"][0]["files"]["SKILL.md"]


@pytest.fixture
def pack(skill_cli, approved, request, tmp_path):
    path = approved.parents[1] / (PACK + ".json")
    path.parent.mkdir()
    manifest = EXAMPLE / "manifest.json"
    if getattr(request, "param", None):
        document = json.loads(manifest.read_text())
        document["contributes"][0].update(request.param)
        manifest = tmp_path / "author.json"
        manifest.write_text(json.dumps(document))
    path.write_bytes(
        subprocess.check_output(
            [skill_cli, "pack-skills", manifest, EXAMPLE / "guide.md"],
            cwd=path.parent,
        )
    )
    return path


@pytest.mark.parametrize(
    ("pack", "tenant_text"),
    [({}, False), ({"prompt": "handoff"}, True)],
    indirect=["pack"],
    ids=["static", "tenant"],
)
async def test_external_pack_and_tenant_guide_share_catalog(gateway, pack, tenant_text):
    approve_package(gateway, PACK).raise_for_status()
    plan = preview(gateway, input=inputs("West")).json()
    receipt = commit(gateway, plan).json()
    async with reader(receipt, skills=True) as client:
        entries = await client.list_skills()
        assert sorted(entry.uri for entry in entries) == [
            GUIDE,
            "skill://shift-checklist/SKILL.md",
        ]
        assert "West handoff" in (await client.read_resource(GUIDE))[0].text
        checklist = (await client.read_resource("skill://shift-checklist/SKILL.md"))[
            0
        ].text
        assert "Confirm who owns the next action" in checklist
        assert ("Prepare the West handoff" in checklist) is tenant_text


def modify_pack(path, change):
    package = json.loads(path.read_text())
    change(package)
    path.write_text(json.dumps(package))


def test_second_pack_cannot_shadow_handoff(gateway, pack):
    modify_pack(pack, lambda p: p["contributes"][0].update(id="handoff"))
    response = approve_package(gateway, PACK)
    assert response.status_code == 409, response.text
    assert "handoff" in response.json()["detail"]


@pytest.mark.parametrize(
    "requires", [{}, {PACKAGE: "2.0.0"}], ids=["unbound", "incompatible"]
)
def test_external_pack_requires_compatible_blueprint_peer(gateway, pack, requires):
    modify_pack(pack, lambda p: p.update(requires=requires))
    assert approve_package(gateway, PACK).status_code == 409


def test_revoking_pack_invalidates_its_uncommitted_preview(gateway, pack):
    approve_package(gateway, PACK).raise_for_status()
    plan = preview(gateway).json()
    gateway.delete("/api/settings/plugins/" + PACK + "/approval").raise_for_status()
    assert commit(gateway, plan).status_code == 409


def test_managed_definition_retains_the_attached_pack_pin(gateway, pack):
    approve_package(gateway, PACK).raise_for_status()
    receipt = commit(gateway, preview(gateway).json()).json()
    definition = f"{API}/servers/{receipt['id']}"
    assert gateway.get(definition).json()["upgrade"] is None
    original = pack.read_bytes()
    pack.write_bytes(original + b"\n")
    approve_package(gateway, PACK).raise_for_status()

    changed = gateway.get(definition).json()
    assert changed["missing_dependencies"] == [PACK]
    assert changed["upgrade"]["id"] == "org.mcpelevator/runbook-studio"
    blocked = gateway.post(f"/api/servers/{receipt['id']}/enable")
    assert (blocked.status_code, blocked.json()["detail"]) == (
        409,
        f"Missing pinned dependencies: {PACK}",
    )
    pack.write_bytes(original)
    approve_package(gateway, PACK).raise_for_status()
    assert gateway.get(definition).json()["missing_dependencies"] == []


@pytest.mark.parametrize("change", ["disable", "replace"])
async def test_live_revocation_removes_only_pack_and_its_bytes(gateway, pack, change):
    approve_package(gateway, PACK).raise_for_status()
    receipt = commit(gateway, preview(gateway).json()).json()
    uri = "skill://shift-checklist/SKILL.md"
    async with reader(receipt, skills=True) as client:
        assert (await client.read_resource(uri))[0].text
        if change == "disable":
            gateway.delete(
                "/api/settings/plugins/" + PACK + "/approval"
            ).raise_for_status()
        else:
            pack.write_bytes(pack.read_bytes() + b"\n")
        assert [e.uri for e in await client.list_skills(cache_mode="bypass")] == [GUIDE]
        with pytest.raises(MCPError):
            await client.read_resource(uri)


def edit_target(receipt):
    return {"server_id": receipt["id"], "revision": receipt["revision"]}


def test_edit_shows_before_and_after_guide_text(gateway, approved):
    original = preview(gateway).json()
    receipt = commit(gateway, original).json()
    updated = preview(gateway, edit=edit_target(receipt), input=inputs("West")).json()
    (skill,) = updated["skills"]
    assert skill["change"] == "modified"
    assert skill["previous_files"] == original["skills"][0]["files"]
    assert "West handoff" in skill["files"]["SKILL.md"]


def test_preview_names_the_effective_tool_in_the_guide(gateway, approved):
    receipt = commit(gateway, preview(gateway).json()).json()
    path = "/api/servers/" + receipt["id"]
    gateway.patch(
        path, json={"tool_overrides": {"search_runbooks": {"name": "find_guides"}}}
    ).raise_for_status()
    (skill,) = preview(gateway, edit=edit_target(receipt)).json()["skills"]
    assert skill["tools"] == ["find_guides"]
    assert "Tools: find_guides" in skill["files"]["SKILL.md"]


def test_rollback_requires_the_guides_reviewed_tool_names(gateway, approved):
    first = commit(gateway, preview(gateway).json()).raise_for_status().json()
    path = "/api/servers/" + first["id"]
    gateway.patch(
        path, json={"tool_overrides": {"search_runbooks": {"name": "find_guides"}}}
    ).raise_for_status()
    edit = preview(gateway, edit=edit_target(first)).raise_for_status().json()
    second = commit(gateway, edit).raise_for_status().json()
    restore = {**edit_target(second), "restore": first["revision"]}
    denied = preview(gateway, edit=restore, input={})
    assert denied.status_code == 409, denied.text
    assert gateway.get(path).json()["command"] == second["revision"]
    gateway.patch(path, json={"tool_overrides": {}}).raise_for_status()
    allowed = preview(gateway, edit=restore, input={}).raise_for_status().json()
    commit(gateway, allowed).raise_for_status()


def test_hidden_tool_removes_dependent_guide_from_edit(gateway, approved):
    first = commit(gateway, preview(gateway).json()).json()
    gateway.patch(
        "/api/servers/" + first["id"], json={"disabled_tools": ["search_runbooks"]}
    ).raise_for_status()
    (removed,) = preview(gateway, edit=edit_target(first)).json()["skills"]
    assert (removed["change"], removed["files"]) == ("removed", {})
    assert "SKILL.md" in removed["previous_files"]


def test_commit_requires_reviewed_tool_names(gateway, approved):
    receipt = commit(gateway, preview(gateway).json()).json()
    plan = preview(gateway, edit=edit_target(receipt)).json()
    gateway.patch(
        "/api/servers/" + receipt["id"], json={"disabled_tools": ["search_runbooks"]}
    ).raise_for_status()
    assert commit(gateway, plan).status_code == 409


async def test_publication_without_skills_still_serves_pages(gateway, mounted):
    modify_pack(mounted, lambda p: p["contributes"].pop())
    approve_package(gateway, PACKAGE).raise_for_status()
    receipt = commit(gateway, preview(gateway).json()).json()
    async with reader(receipt) as client:
        assert (await client.read_resource("runbook://guides/on-call"))[
            0
        ].text == "Page the duty engineer."


async def test_pack_files_match_reviewed_bytes_in_the_resource_catalog(gateway, pack):
    modify_pack(
        pack,
        lambda p: p["contributes"][0].update(
            files={"references/notes.md": "Résumé\r\n"}
        ),
    )
    approve_package(gateway, PACK).raise_for_status()
    plan = preview(gateway).json()
    receipt = commit(gateway, plan).json()
    async with reader(receipt, skills=True) as client:
        root = "skill://shift-checklist/"
        skill = await client.get_skill(root + "SKILL.md")
        note = next(
            file for file in skill.resources if file.uri == root + "references/notes.md"
        )
        assert note.size == 10
        assert (await client.read_resource(note.uri))[0].text == "Résumé\r\n"


def test_skill_file_cannot_shadow_a_published_page(gateway, mounted):
    from test_blueprints import author

    package = json.loads(mounted.read_text())
    package["worker"]["source"] = author("""return {"result": {
        "title": "Collision", "tools": ["search_runbooks"], "resources": ["skill://handoff/SKILL.md"],
        "prompts": ["handoff"], "publication": {
            "pages": {"skill://handoff/SKILL.md": "Other content"}, "messages": {"handoff": "Prepare"}
        }
    }}""")
    mounted.write_text(json.dumps(package))
    approve_package(gateway, PACKAGE).raise_for_status()
    response = preview(gateway)
    assert response.status_code == 409
    assert GUIDE in response.json()["detail"]


async def test_approved_new_version_preserves_committed_guide_bytes(gateway, pack):
    approve_package(gateway, PACK).raise_for_status()
    old = commit(gateway, preview(gateway).json()).json()
    async with reader(old, skills=True) as client:
        uri = "skill://shift-checklist/SKILL.md"
        original = (await client.read_resource(uri))[0].text

        def version_two(package):
            package["version"] = "2.0.0"
            package["contributes"][0]["instructions"] = "New checklist"

        modify_pack(pack, version_two)
        approve_package(gateway, PACK).raise_for_status()
        assert (await client.read_resource(uri))[0].text == original


async def test_revision_binds_catalog_digest_and_file_together(gateway, approved):
    first = commit(gateway, preview(gateway, input=inputs("East")).json()).json()
    pending = preview(gateway, edit=edit_target(first), input=inputs("West")).json()

    async def read(revision, title):
        async with reader(revision, skills=True) as client:
            entry = await client.get_skill(GUIDE)
            (file,) = entry.resources
            (block,) = await client.read_resource(file.uri)
            assert f"Prepare the {title} handoff" in block.text
            assert (
                file.digest
                == "sha256:" + hashlib.sha256(block.text.encode()).hexdigest()
            )
            return file.digest

    original = await read(first, "East")
    second = commit(gateway, pending).json()
    assert await read(second, "West") != original
    assert await read(first, "East") == original


async def test_pack_upgrade_and_rollback_serve_the_reviewed_guide(gateway, pack):
    approve_package(gateway, PACK).raise_for_status()
    first = preview(gateway).json()
    published = commit(gateway, first)
    published.raise_for_status()
    modify_pack(pack, lambda p: p["contributes"][0].update(instructions="New guide"))
    approve_package(gateway, PACK).raise_for_status()
    upgrade = preview(gateway, edit={**edit_target(published.json()), "upgrade": True}).json()
    second = commit(gateway, upgrade).json()
    rollback = preview(
        gateway, edit={**edit_target(second), "restore": first["preview_id"]}, input={}
    ).json()
    assert rollback["pins"] == first["pins"]
    assert rollback["pins"][PACK] != upgrade["pins"][PACK]
    restored = commit(gateway, rollback).json()
    definition = gateway.get(f"{API}/servers/{restored['id']}").json()
    assert definition["pins"] == first["pins"]
    assert len({first["preview_id"], second["revision"], restored["revision"]}) == 3

    def guide(plan):
        return next(s["files"]["SKILL.md"] for s in plan["skills"] if s["origin"] == PACK)

    assert guide(rollback) == guide(first)
    assert guide(upgrade) != guide(first)
    for receipt, reviewed in [(restored, first), (second, upgrade)]:
        async with reader(receipt) as client:
            (block,) = await client.read_resource("skill://shift-checklist/SKILL.md")
            assert block.text == guide(reviewed)


def test_optional_pack_with_unavailable_tool_leaves_publisher_usable(gateway, pack):
    modify_pack(pack, lambda p: p["contributes"][0].update(tools=["retired_tool"]))
    approve_package(gateway, PACK).raise_for_status()
    response = preview(gateway)
    response.raise_for_status()
    assert [skill["name"] for skill in response.json()["skills"]] == ["handoff"]


async def test_live_guide_requires_current_tool_bindings(gateway, approved):
    receipt = commit(gateway, preview(gateway).json()).json()
    async with reader(receipt, skills=True) as client:
        assert [e.uri for e in await client.list_skills()] == [GUIDE]
        gateway.patch(
            "/api/servers/" + receipt["id"],
            json={"tool_overrides": {"search_runbooks": {"name": "find"}}},
        ).raise_for_status()
        assert await client.list_skills(cache_mode="bypass") == []
        with pytest.raises(MCPError):
            await client.read_resource(GUIDE)


def test_expanded_skill_files_fit_one_publication_frame(gateway, mounted):
    from test_blueprints import author

    package = json.loads(mounted.read_text())
    spec = package["contributes"][1]
    package["contributes"].extend({**spec, "id": f"guide-{i}"} for i in range(12))
    package["worker"]["source"] = author("""return {"result": {
        "title": "Course", "tools": ["search_runbooks"], "resources": [],
        "prompts": ["handoff"], "publication": {"pages": {}, "messages": {"handoff": "A" * 100000}}
    }}""")
    mounted.write_text(json.dumps(package))
    approve_package(gateway, PACKAGE).raise_for_status()
    assert preview(gateway).status_code == 413


def test_skill_pack_must_request_publication_authority(gateway, pack):
    modify_pack(pack, lambda p: p.update(requests=[]))
    response = approve_package(gateway, PACK)
    assert response.status_code == 409
    assert "server.publish" in response.json()["detail"]


def test_edit_does_not_return_revoked_pack_bytes(gateway, pack):
    approve_package(gateway, PACK).raise_for_status()
    receipt = commit(gateway, preview(gateway).json()).json()
    gateway.delete("/api/settings/plugins/" + PACK + "/approval").raise_for_status()
    response = preview(gateway, edit=edit_target(receipt))
    response.raise_for_status()
    removed = next(
        skill for skill in response.json()["skills"] if skill["origin"] == PACK
    )
    assert removed["change"] == "removed"
    assert "Confirm who owns" not in response.text
