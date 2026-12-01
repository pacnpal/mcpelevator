"""mcpelevator's own export format: every server out, secrets withheld, lossless back in."""

from __future__ import annotations

import inspect
import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from conftest import LOOPBACK

from app import sealed
from app.main import app
from app.registry import portable, service


@pytest.fixture
def session():
    from app.db import models  # noqa: F401 — register tables

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def test_portable_covers_every_launch_field():
    """A new prepare_server field must be exported (or deliberately left out here)."""
    params = set(inspect.signature(service.prepare_server).parameters) - {"session"}
    not_exported = {
        "secret_env",  # values withheld; keys listed under withheld_env
        "oauth_client_secret",  # withheld; flagged by withheld_oauth_client_secret
        "enabled", "source", "owner_id",  # an import always creates disabled, owned rows
        "inherited_tool_policies",  # reviewed on this instance; such servers are omitted
        "warnings_sink",
    }
    exported = set(portable.PortableServer.model_fields) - portable._EXPORT_ONLY
    assert params - not_exported == exported


def test_export_withholds_secrets_and_round_trips(session):
    server = service.create_server(
        session,
        name="Search",
        runner="uvx",
        command="uvx",
        args=["mcp-search", "--fast"],
        env={"REGION": "eu", "API_KEY": "s3cret"},
        secret_env=["API_KEY"],
        disabled_tools=["admin_reset"],
        tool_overrides={"search": {"name": "web_search", "description": "Search the web"}},
        idle_timeout_s=120,
        health_check_tool="web_search",
        health_check_arguments={"q": "ping"},
        enabled=False,
    )
    remote = service.create_server(
        session,
        name="Upstream",
        runner="remote",
        command="https://up.example/mcp",
        args=["sse"],
        env={"Authorization": "Bearer t0ken"},
        secret_env=["Authorization"],
        oauth=True,
        oauth_client_id="client-1",
        oauth_client_secret="client-secret",
    )

    doc = portable.export_servers([server, remote])
    text = doc.model_dump_json()
    assert "s3cret" not in text and "t0ken" not in text and sealed.PREFIX not in text
    assert doc.format == "mcpelevator.servers" and doc.version == 1
    first, second = doc.servers
    assert first.env == {"REGION": "eu"} and first.withheld_env == ["API_KEY"]
    assert second.env == {} and second.withheld_env == ["Authorization"]

    created, skipped, warnings = portable.import_servers(session, json.loads(text))
    assert skipped == []
    by_name = {s.name: s for s in created}
    copy = next(s for s in created if s.id != server.id and s.runner == "uvx")
    assert copy.id != server.id and copy.slug != server.slug
    assert copy.enabled is False and copy.source == "import"
    assert (copy.command, copy.args, copy.env) == ("uvx", ["mcp-search", "--fast"], {"REGION": "eu"})
    assert copy.disabled_tools == ["admin_reset"]
    assert copy.tool_overrides == {"search": {"name": "web_search", "description": "Search the web"}}
    assert (copy.idle_timeout_s, copy.health_check_tool, copy.health_check_arguments) == (
        120, "web_search", {"q": "ping"}
    )
    remote_copy = next(s for s in by_name.values() if s.runner == "remote")
    assert (remote_copy.command, remote_copy.args, remote_copy.oauth_client_id) == (
        "https://up.example/mcp", ["sse"], "client-1"
    )
    notes = {w["name"]: " ".join(w["warnings"]) for w in warnings}
    assert "API_KEY" in notes[copy.name]
    assert "Authorization" in notes[remote_copy.name]
    assert "OAuth client secret" in notes[remote_copy.name]
    assert remote_copy.oauth is True and remote_copy.oauth_client_secret is None
    assert "client-secret" not in text


def test_export_reads_a_legacy_row_with_null_columns(session):
    """An upgraded instance's rows can hold NULL in every nullable column (added by
    db._add_missing_columns): one such row must not fail the whole export."""
    from app.db.models import Server

    server = service.create_server(session, name="Old", runner="command", command="/bin/true")
    for column in Server.__table__.columns:
        if column.nullable and column.name in portable.PortableServer.model_fields:
            setattr(server, column.name, None)
    exported = portable.export_servers([server]).servers[0]
    assert (exported.args, exported.env, exported.disabled_tools, exported.tool_overrides) == (
        [], {}, [], {}
    )


def test_import_skips_bad_entries_and_local_runners_for_members(session):
    doc = {
        "format": "mcpelevator.servers",
        "version": 1,
        "servers": [
            {"name": "local", "runner": "npx", "command": "npx", "args": ["-y", "x"]},
            {"name": "api", "runner": "openapi", "command": "https://api.example/openapi.json"},
            {"name": "typo", "runner": "remote", "command": "https://x/mcp", "headerz": {}},
            {"name": "ghost", "runner": "teleport", "command": "x"},
        ],
    }
    created, skipped, _ = portable.import_servers(session, doc, allow_local=False)
    assert [s.name for s in created] == ["api"]
    assert created[0].runner == "openapi"
    reasons = {s["name"]: s["reason"] for s in skipped}
    assert "local-runner" in reasons["local"]
    assert "headerz" in reasons["typo"]
    assert "teleport" in reasons["ghost"]


def test_import_refuses_unknown_version(session):
    with pytest.raises(ValueError, match="version"):
        portable.import_servers(session, {"format": "mcpelevator.servers", "version": 9, "servers": []})


def test_export_api_round_trip():
    with TestClient(app) as c:
        made = c.post(
            "/api/servers",
            json={
                "name": "Portable one",
                "runner": "command",
                "command": "/bin/true",
                "env": {"MODE": "fast", "TOKEN": "hush"},
                "secret_env": ["TOKEN"],
            },
            headers=LOOPBACK,
        )
        assert made.status_code == 201, made.text
        source_id = made.json()["id"]
        new_ids: list[str] = []
        try:
            everything = c.get("/api/servers/export", headers=LOOPBACK)
            assert everything.status_code == 200, everything.text
            assert everything.headers["cache-control"] == "no-store"
            names = [s["name"] for s in everything.json()["servers"]]
            assert "Portable one" in names
            # The built-in control server is instance-bound: never exported.
            assert all(s["runner"] != "mcpelevator" for s in everything.json()["servers"])
            assert all(o["name"] != "mcpelevator" for o in everything.json()["omitted"])

            one = c.get(f"/api/servers/export?ids={source_id}", headers=LOOPBACK).json()
            assert [s["name"] for s in one["servers"]] == ["Portable one"]
            assert one["servers"][0]["env"] == {"MODE": "fast"}
            assert one["servers"][0]["withheld_env"] == ["TOKEN"]
            assert "hush" not in json.dumps(one)

            assert c.get("/api/servers/export?ids=nope", headers=LOOPBACK).status_code == 404

            imported = c.post("/api/servers/import", json=one, headers=LOOPBACK)
            assert imported.status_code == 201, imported.text
            body = imported.json()
            new_ids = [s["id"] for s in body["created"]]
            assert len(new_ids) == 1 and body["skipped"] == []
            assert "TOKEN" in " ".join(body["warnings"][0]["warnings"])
            detail = c.get(f"/api/servers/{new_ids[0]}", headers=LOOPBACK).json()
            assert detail["env"] == {"MODE": "fast"} and detail["enabled"] is False
        finally:
            for sid in [source_id, *new_ids]:
                c.delete(f"/api/servers/{sid}", headers=LOOPBACK)


@pytest.mark.parametrize("version", [True, 1.0, "1"])
def test_import_requires_an_integer_format_version(session, version):
    with pytest.raises(ValueError, match="version"):
        portable.import_servers(session, {"format": portable.FORMAT, "version": version, "servers": []})


def test_import_rejects_unknown_document_format_but_accepts_a_legacy_server_named_format():
    with TestClient(app) as client:
        unknown = {"format": "other.servers", "version": 1, "servers": []}
        response = client.post("/api/servers/import", json=unknown, headers=LOOPBACK)
        assert response.status_code == 400 and "format" in response.json()["detail"]
        legacy = client.post("/api/servers/import", json={"format": {"url": "https://inventory.example/mcp"}}, headers=LOOPBACK)
        assert legacy.status_code == 201
        server = legacy.json()["created"][0]
        assert server["name"] == "format"
        client.delete(f"/api/servers/{server['id']}", headers=LOOPBACK)


@pytest.mark.parametrize("declaration", ["withheld_env", "required_env"])
def test_import_skips_conflicting_plaintext_and_binding_declarations(session, declaration):
    data = {"format": portable.FORMAT, "version": 1, "servers": [
        {"name": "Needs binding", "runner": "command", "command": "echo",
         declaration: ["EXAMPLE_KEY"], "env": {"EXAMPLE_KEY": "example-value"}},
        {"name": "Valid", "runner": "command", "command": "echo"},
    ]}
    created, skipped, _ = portable.import_servers(session, data)
    assert [server.name for server in created] == ["Valid"]
    assert len(skipped) == 1 and "EXAMPLE_KEY" in skipped[0]["reason"]
    assert "example-value" not in skipped[0]["reason"]


def test_export_lists_personal_account_servers_as_instance_bound(session):
    from app.account_setup.runtime import profile_for

    managed = service.create_server(session, name="Personal account", runner="command", command="echo")
    managed.account_profile_env = "ACCOUNT_REF"
    legacy = service.create_server(session, name="Legacy account", runner="command", command="echo")
    legacy.env = {"APP_PROFILE": profile_for(legacy)}
    ordinary = service.create_server(session, name="Ordinary", runner="command", command="echo")
    exported = portable.export_servers([ordinary, managed, legacy])
    assert [entry.name for entry in exported.servers] == ["Ordinary"]
    assert [entry.name for entry in exported.omitted if "personal account" in entry.reason] == [
        "Personal account", "Legacy account"
    ]


@pytest.mark.parametrize("runner, command", [
    ("remote", "https://inventory.example/mcp"),
    ("openapi", "https://inventory.example/openapi.json"),
    ("graphql", "https://inventory.example/graphql"),
])
def test_export_omits_credential_headers_on_existing_http_servers(session, runner, command):
    server = service.create_server(session, name="Inventory", runner=runner, command=command,
                                  env={"aUtHoRiZaTiOn": "demo", "X-API-Key": "fixture", "X-Region": "east"})
    exported = portable.export_servers([server]).servers[0]
    assert exported.env == {"X-Region": "east"}
    assert exported.withheld_env == ["X-API-Key", "aUtHoRiZaTiOn"]
