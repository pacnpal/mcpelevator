"""Exercise detached definitions through the same control API as the dashboard."""

import pytest
from app.config import get_settings
from app.main import app
from conftest import LOOPBACK, mint_token
from fastapi.testclient import TestClient
from test_blueprints import approve, author
from test_blueprints import install as mount_blueprint
from test_contributed_tool_policy import APPROVAL as POLICY_APPROVAL
from test_contributed_tool_policy import policy_package
from test_runbook_publication import control_enabled as enable_control_mcp
from test_runbook_publication import owners as member_credentials

__all__ = ["enable_control_mcp", "member_credentials", "mount_blueprint", "policy_package"]

API = "/api/blueprints/org.example/studio"
SERVERS = "/api/servers"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr("app.db._engine", None)
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    with TestClient(app, headers=LOOPBACK) as client:
        yield client


@pytest.fixture
def gateway(client):
    return client


def launch_worker(runner, command, args=(), required_env=()):
    launch = {
        "runner": runner,
        "command": command,
        "args": list(args),
        "required_env": list(required_env),
    }
    return author(f"""
        return {{"result": {{
            "title": request["params"]["input"]["title"],
            "tools": [], "resources": [], "prompts": [],
            "detached": {launch!r},
        }}}}
    """)


@pytest.fixture
def package(mount_blueprint):
    return mount_blueprint(
        grants=["server.plan"],
        worker=launch_worker(
            "remote", "https://upstream.example/mcp", required_env=["Authorization"]
        ),
    )


def test_detached_authoring_grant_is_reviewable(client, package):
    assert client.get("/api/settings/plugins").json()[0]["grants"] == ["server.plan"]


@pytest.fixture
def wizard(client, package):
    approve(client).raise_for_status()
    return package


def preview(client, headers=None):
    return client.post(
        API + "/preview", json={"input": {"title": "Example"}}, headers=headers
    )


def commit(client, plan, headers=None, **kwargs):
    return client.post(
        API + "/commit",
        json={"preview_id": plan["preview_id"], **kwargs},
        headers=headers,
    )


def test_blueprint_creates_disabled_server_on_existing_runner(client, wizard):
    response = preview(client)
    assert response.status_code == 200, response.text
    assert response.json()["execution"] == "detached"
    created = commit(client, response.json())
    created.raise_for_status()
    detail = client.get(f"{SERVERS}/{created.json()['id']}").json()
    assert (detail["runner"], detail["command"], detail["enabled"]) == (
        "remote",
        "https://upstream.example/mcp",
        False,
    )


def test_listing_restored_bindings_never_changes_the_env_key(client, mount_blueprint, tmp_path):
    from cryptography.fernet import Fernet
    from sqlmodel import Session

    from app import sealed
    from app.db import get_engine, repo

    mount_blueprint(grants=["server.plan"], worker=launch_worker(
        "command", "echo", required_env=["FIXTURE_PROFILE"],
    ))
    approve(client).raise_for_status()
    server_id = commit(client, preview(client).json()).json()["id"]
    ordinary = client.post(SERVERS, json={
        "name": "Ordinary", "runner": "command", "command": "echo", "enabled": False,
    }).json()["id"]
    # A restored database contains ciphertext from the original installation.
    key = Fernet.generate_key()
    with Session(get_engine()) as session:
        row = repo.get_server(session, server_id)
        row.env = {"FIXTURE_PROFILE": sealed.PREFIX + Fernet(key).encrypt(b"fixture").decode()}
        session.add(row)
        session.commit()

    def check(available):
        result = client.get(SERVERS)
        result.raise_for_status()
        rows = {s["id"]: s for s in result.json()}
        assert rows[server_id]["can_start"] is available
        assert rows[server_id]["requires_owner_token"] is not available
        assert rows[ordinary]["can_start"] is True

    key_file = tmp_path / "env.key"
    check(False)
    assert not key_file.exists()
    key_file.write_bytes(b"invalid restored key")
    check(False)
    assert key_file.read_bytes() == b"invalid restored key"
    key_file.unlink()
    key_file.mkdir()
    check(False)
    assert key_file.is_dir()
    key_file.rmdir()
    key_file.write_bytes(key)
    check(True)


def test_missing_binding_prevents_enabling_the_server(client, wizard):
    created = commit(client, preview(client).json()).json()
    path = f"{SERVERS}/{created['id']}"
    response = client.post(path + "/enable")
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Missing bindings: Authorization"
    assert client.get(path).json()["enabled"] is False


def test_export_keeps_binding_names_and_omits_values(client, wizard):
    created = commit(client, preview(client).json()).json()
    path = f"{SERVERS}/{created['id']}"
    client.patch(
        path,
        json={
            "env": {
                "Authorization": "Bearer synthetic-source-secret",
                "X-Api-Key": "synthetic-unmarked",
            },
            "secret_env": ["Authorization"],
        },
    ).raise_for_status()

    exported = client.get(path + "/definition")
    assert exported.status_code == 200, exported.text
    assert exported.json()["launch"]["required_env"] == ["Authorization", "X-Api-Key"]
    assert "synthetic-source-secret" not in exported.text
    assert "synthetic-unmarked" not in exported.text
    assert "<hidden>" not in exported.text


def test_second_owner_imports_after_wizard_removal(client, wizard, member_credentials):
    ada, bea = member_credentials
    original = commit(client, preview(client, ada).json(), ada).json()
    path = f"{SERVERS}/{original['id']}"
    client.patch(
        path,
        json={
            "env": {"Authorization": "Bearer ada-synthetic"},
            "secret_env": ["Authorization"],
        },
        headers=ada,
    ).raise_for_status()
    wizard.unlink()
    assert client.get(path + "/definition", headers=bea).status_code == 404
    exported = client.get(path + "/definition", headers=ada)
    exported.raise_for_status()
    imported = client.post(
        SERVERS + "/import-definition", json=exported.json(), headers=bea
    )
    assert imported.status_code == 201, imported.text
    imported_path = f"{SERVERS}/{imported.json()['id']}"
    detail = client.get(imported_path, headers=bea).json()
    assert (detail["slug"], detail["enabled"], detail["env"]) == (
        "example-2",
        False,
        {},
    )
    assert client.get(imported_path, headers=ada).status_code == 404


def test_detached_clone_uses_fresh_bindings(client, wizard, member_credentials):
    ada, _ = member_credentials
    created = commit(client, preview(client, ada).json(), ada).json()
    path = f"{SERVERS}/{created['id']}"
    client.patch(
        path,
        json={
            "env": {"Authorization": "Bearer original-owner-secret"},
            "secret_env": ["Authorization"],
        },
        headers=ada,
    ).raise_for_status()

    clone = client.post(path + "/clone", json={"name": "Second copy"}, headers=ada)
    clone.raise_for_status()
    copy_path = f"{SERVERS}/{clone.json()['id']}"
    assert client.get(copy_path, headers=ada).json()["env"] == {}
    assert client.get(copy_path + "/definition", headers=ada).json()["launch"][
        "required_env"
    ] == ["Authorization"]


@pytest.fixture
def local_wizard(client, mount_blueprint):
    mount_blueprint(grants=["server.plan"], worker=launch_worker("command", "echo"))
    approve(client).raise_for_status()


def test_restricted_member_cannot_preview_local_plan(
    client, local_wizard, member_credentials
):
    ada, _ = member_credentials
    denied = preview(client, ada)
    assert denied.status_code == 403, denied.text


def test_list_reflects_revoked_local_runner_permission(client, local_wizard, member_credentials):
    owner, _ = member_credentials
    admin = {"Authorization": "Bearer " + mint_token("control")}
    owner_id = client.get("/api/auth/status", headers=owner).json()["user"]["id"]
    user_path = f"/api/users/{owner_id}"
    client.patch(user_path, headers=admin, json={"local_runners": True}).raise_for_status()
    plan = preview(client, owner)
    plan.raise_for_status()
    created = commit(client, plan.json(), owner)
    created.raise_for_status()
    server_id = created.json()["id"]

    def can_start(headers):
        servers = client.get(SERVERS, headers=headers).json()
        return next(server for server in servers if server["id"] == server_id)["can_start"]

    assert can_start(owner) is True
    client.patch(user_path, headers=admin, json={"local_runners": False}).raise_for_status()
    assert can_start(owner) is False
    assert can_start(admin) is True
    assert client.post(f"{SERVERS}/{server_id}/enable", headers=owner).status_code == 403


def test_preview_and_enable_apply_effective_docker_runner(client, mount_blueprint):
    mount_blueprint(
        grants=["server.plan"],
        worker=launch_worker(
            "command", "docker", ["run", "--rm", "example.invalid/fixture:1"]
        ),
    )
    approve(client).raise_for_status()
    reviewed = preview(client)
    reviewed.raise_for_status()
    assert reviewed.json()["detached"]["runner"] == "docker"
    created = commit(client, reviewed.json())
    created.raise_for_status()
    path = f"{SERVERS}/{created.json()['id']}"
    response = client.post(path + "/enable")
    assert response.status_code == 400
    assert "Docker runner is disabled" in response.json()["detail"]
    assert client.get(path).json()["enabled"] is False


def test_missing_pinned_dependency_is_visible_in_bound_definition(
    client, mount_blueprint
):
    dependency = mount_blueprint(
        name="content",
        contributions=[
            {
                "id": "content",
                "point": "server.blueprint@1",
                "inputSchema": {"type": "object", "properties": {}, "required": []},
            }
        ],
    )
    approve(client, "org.example/content").raise_for_status()
    mount_blueprint(
        grants=["server.publish"],
        requires={"org.example/content": "1.0.0"},
        worker=author("""
        return {"result": {
            "title": "Article", "tools": [], "resources": [], "prompts": [],
            "publication": {"pages": {}, "messages": {}},
        }}
    """),
    )
    approve(client).raise_for_status()
    reviewed = preview(client).json()
    assert reviewed["execution"] == "plugin-backed"
    server_id = commit(client, reviewed).json()["id"]
    dependency.unlink()
    definition = client.get(f"{API}/servers/{server_id}")
    definition.raise_for_status()
    assert definition.json()["missing_dependencies"] == ["org.example/content"]
    assert definition.json()["input"] == {"title": "Example"}
    blocked = client.post(f"{SERVERS}/{server_id}/enable")
    assert blocked.status_code == 409, blocked.text
    assert "org.example/content" in blocked.json()["detail"]


@pytest.fixture
def stdio_wizard(client, mount_blueprint):
    import sys

    code = """
from os import environ
from fastmcp import FastMCP

server = FastMCP("detached")

@server.tool
def lab() -> str:
    return {"synthetic-ada": "Ada", "synthetic-bea": "Bea"}[environ["LAB_BINDING"]]

server.run()
"""
    path = mount_blueprint(
        grants=["server.plan"],
        worker=launch_worker("command", sys.executable, ["-c", code], ["LAB_BINDING"]),
    )
    approve(client).raise_for_status()
    return path


def test_detached_serves_distinct_owner_bindings_after_wizard_removal(
    client, stdio_wizard, member_credentials
):
    import time

    import httpx
    from conftest import mint_token
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async def read_lab(route, credential):
        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
                headers={**LOOPBACK, "Authorization": f"Bearer {credential}"},
            ) as http,
            streamable_http_client("http://test" + route, http_client=http) as (
                read,
                write,
            ),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            result = await session.call_tool("lab")
            assert not result.is_error
            return result.content[0].text

    admin = {"Authorization": "Bearer " + mint_token("control")}
    for user in client.get("/api/users", headers=admin).json():
        client.patch(
            f"/api/users/{user['id']}", headers=admin, json={"local_runners": True}
        ).raise_for_status()

    ada, bea = member_credentials
    reviewed = preview(client, ada)
    reviewed.raise_for_status()
    original = commit(client, reviewed.json(), ada)
    original.raise_for_status()
    stdio_wizard.unlink()
    original_path = f"{SERVERS}/{original.json()['id']}"
    exported = client.get(original_path + "/definition", headers=ada)
    exported.raise_for_status()
    imported = client.post(
        SERVERS + "/import-definition", json=exported.json(), headers=bea
    )
    imported.raise_for_status()
    active = []
    try:
        for info, owner, lab in [
            (original.json(), ada, "Ada"),
            (imported.json(), bea, "Bea"),
        ]:
            path = f"{SERVERS}/{info['id']}"
            client.patch(
                path,
                headers=owner,
                json={
                    "auth_provider": "bearer",
                    "env": {"LAB_BINDING": "synthetic-" + lab.lower()},
                    "secret_env": ["LAB_BINDING"],
                },
            ).raise_for_status()
            token = client.post(
                "/api/tokens", headers=owner, json={"name": lab, "scope": info["id"]}
            )
            token.raise_for_status()
            client.post(path + "/enable", headers=owner).raise_for_status()
            active.append((path, owner, info["slug"], token.json()["token"], lab))
        for path, owner, slug, token, lab in active:
            until = time.monotonic() + 20
            while (detail := client.get(path, headers=owner).json())[
                "state"
            ] != "running":
                assert not detail["last_error"] and time.monotonic() < until, detail[
                    "last_error"
                ]
                time.sleep(0.1)
            assert client.portal.call(read_lab, f"/s/{slug}/mcp", token) == lab
        denied = client.post(
            f"/s/{active[0][2]}/mcp",
            headers={
                "Authorization": "Bearer " + active[1][3],
            },
            json={},
        )
        assert denied.status_code in (401, 403)
    finally:
        for path, owner, *_ in active:
            client.post(path + "/disable", headers=owner)


def test_detached_clone_preserves_exposure_policy(client, wizard):
    created = commit(client, preview(client).json()).json()
    path = f"{SERVERS}/{created['id']}"
    client.patch(
        path,
        json={
            "auth_provider": "bearer",
            "mcp_http": False,
            "rest_openapi": True,
            "disabled_tools": ["private_lookup"],
        },
    ).raise_for_status()

    clone = client.post(path + "/clone", json={"name": "Same exposure"})
    clone.raise_for_status()
    detail = client.get(f"{SERVERS}/{clone.json()['id']}").json()
    assert (
        detail["auth_provider"],
        detail["transports"],
        detail["disabled_tools"],
    ) == ("bearer", {"mcp_http": False, "rest_openapi": True}, ["private_lookup"])


def test_control_mcp_transfers_only_the_portable_definition(
    enable_control_mcp, client, wizard, member_credentials
):
    from test_control_mcp import _call

    ada, bea = member_credentials
    review = preview(client, ada).json()
    original = commit(client, review, ada).json()
    source = {"server_id": original["id"]}
    error, definition = _call(client, "export_server_definition", source, ada)
    assert not error, definition
    error, denied = _call(client, "export_server_definition", source, bea)
    assert error and "404" in denied
    error, imported = _call(
        client, "import_server_definition", {"definition": definition}, bea
    )
    assert not error, imported
    detail = client.get(f"{SERVERS}/{imported['id']}", headers=bea).json()
    assert (detail["enabled"], detail["missing_bindings"]) == (False, ["Authorization"])


def test_required_binding_is_sealed_even_when_client_does_not_mark_it(client, wizard):
    created = commit(client, preview(client).json()).json()
    path = f"{SERVERS}/{created['id']}"
    updated = client.patch(
        path, json={"env": {"Authorization": "Bearer synthetic-fresh"}}
    )
    updated.raise_for_status()
    detail = client.get(path).json()
    assert detail["env"] == {"Authorization": "<hidden>"}
    assert detail["missing_bindings"] == []


def test_export_preserves_http_binding_names_with_dots(client, wizard):
    created = commit(client, preview(client).json()).json()
    path = f"{SERVERS}/{created['id']}"
    client.patch(path, json={"env": {"X.Lab": "synthetic-label"}}).raise_for_status()
    exported = client.get(path + "/definition")
    exported.raise_for_status()
    assert exported.json()["launch"]["required_env"] == ["Authorization", "X.Lab"]



def test_policy_bound_detached_clone_cannot_lose_its_pinned_policy(client, policy_package, wizard):
    receipt = commit(client, preview(client).json())
    receipt.raise_for_status()
    source = f"{SERVERS}/{receipt.json()['id']}"
    client.put(POLICY_APPROVAL, json=policy_package).raise_for_status()
    bound = source + "/tool-policies"
    client.put(bound, json={"policies": ["org.example/review"]}).raise_for_status()
    saved = client.get(bound).json()
    client.delete(POLICY_APPROVAL).raise_for_status()

    copy = client.post(source + "/clone")
    copy.raise_for_status()
    clone_policies = client.get(f"{SERVERS}/{copy.json()['id']}/tool-policies").json()
    exported = client.get(source + "/definition")
    assert (clone_policies, exported.status_code) == (saved, 409)


def test_workspace_change_grant_cannot_issue_a_detached_plan(client, mount_blueprint):
    mount_blueprint(
        grants=["workspace.change"],
        worker=launch_worker("remote", "https://upstream.example/mcp"),
    )
    approve(client).raise_for_status()
    response = preview(client)
    assert (response.status_code, response.json()["detail"]) == (
        403, "Detached plan grant required"
    )


def test_detached_commit_rechecks_local_runner_permission(
    client, local_wizard, member_credentials
):
    from conftest import mint_token

    ada, _ = member_credentials
    admin = {"Authorization": "Bearer " + mint_token("control")}
    users = client.get("/api/users", headers=admin).json()
    user = next(row for row in users if row["name"] == "Ada")
    permission = f"/api/users/{user['id']}"
    client.patch(permission, headers=admin, json={"local_runners": True}).raise_for_status()
    reviewed = preview(client, ada)
    reviewed.raise_for_status()
    client.patch(permission, headers=admin, json={"local_runners": False}).raise_for_status()
    assert commit(client, reviewed.json(), ada).status_code == 403
    assert client.get(SERVERS, headers=ada).json() == []
