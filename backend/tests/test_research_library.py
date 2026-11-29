"""The dashboard Library browses a managed MCP Server over the control API."""

import sys
import time
from pathlib import Path

import pytest
from conftest import LOOPBACK, mint_token
from fastapi.testclient import TestClient
from fastmcp import Client

from app.bridge.host import build_proxy
from app.main import app

FIXTURE = Path(__file__).with_name("library_stdio_fixture.py")


def _create_managed_library(client, headers, **overrides):
    created = client.post(
        "/api/servers",
        json={
            "name": "Research library", "runner": "command", "command": sys.executable,
            "args": [str(FIXTURE)], **overrides,
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    return f"/api/servers/{created.json()['id']}"


def _wait_for_library(client, path, headers, done):
    deadline = time.monotonic() + 15
    while True:
        response = client.get(path, headers=headers)
        assert response.status_code == 200, response.text
        detail = response.json()
        if done(detail) or detail["state"] == "failed":
            return detail
        assert time.monotonic() < deadline, detail
        time.sleep(0.05)


def test_managed_library_lists_both_papers_and_only_owner_opens_passage(library_members):
    client, owner, other = library_members
    path = _create_managed_library(client, owner)
    try:
        assert client.post(f"{path}/enable", headers=owner).status_code == 200
        detail = _wait_for_library(client, path, owner, lambda item: item["state"] == "running")
        assert detail["state"] == "running", detail
        response = client.get(f"{path}/library", headers=owner)
        assert response.status_code == 200, response.text
        body = response.json()
        assert [(item["title"], item["uri"]) for item in body["resources"]] == [
            ("Coastal observations", "research://papers/winds/abstract"),
            ("Coastal observations", "research://papers/tides/abstract"),
        ]
        assert body["templates"] == []  # The upstream returns method-not-found for templates.
        reference = {"uri": body["resources"][1]["uri"]}
        passage = client.post(f"{path}/library/read", json=reference, headers=owner)
        assert passage.status_code == 200, passage.text
        assert passage.json()["contents"] == [{
            "uri": "research://papers/tides/abstract", "mime_type": "text/plain",
            "text": "Tidal measurements at dawn.",
        }]
        assert client.post(f"{path}/library/read", json=reference, headers=other).status_code == 404
    finally:
        client.delete(path, headers=owner)


def test_managed_prompts_only_server_lists_prompt(library_members):
    client, owner, _ = library_members
    path = _create_managed_library(client, owner, args=[str(FIXTURE), "prompts"])
    try:
        assert client.post(f"{path}/enable", headers=owner).status_code == 200
        detail = _wait_for_library(client, path, owner, lambda item: item["state"] == "running")
        assert detail["state"] == "running", detail
        catalog = client.get(f"{path}/library", headers=owner)
        assert catalog.status_code == 200, catalog.text
        assert [prompt["name"] for prompt in catalog.json()["prompts"]] == ["review"]
    finally:
        client.delete(path, headers=owner)


def test_managed_zero_tool_library_still_requires_configured_health(library_members):
    client, owner, _ = library_members
    path = _create_managed_library(client, owner, health_check_command="exit 17")
    try:
        assert client.post(f"{path}/enable", headers=owner).status_code == 200
        detail = _wait_for_library(client, path, owner, lambda item: (
            item["state"] == "running" or
            (item["startup_status"] or {}).get("phase") == "retry_wait"
        ))
        assert detail["state"] != "running", detail
        evidence = (detail["startup_status"] or {}).get("message") or detail["last_error"]
        assert "health check failed: exited with code 17" in evidence
    finally:
        client.delete(path, headers=owner)


def test_stopped_library_reports_it_is_unavailable():
    with TestClient(app) as client:
        created = client.post("/api/servers", json={"name": "Stopped library", "command": "echo"}, headers=LOOPBACK)
        assert created.status_code == 201, created.text
        path = f"/api/servers/{created.json()['id']}"
        try:
            response = client.get(f"{path}/library", headers=LOOPBACK)
            assert response.status_code == 409, response.text
        finally:
            client.delete(path, headers=LOOPBACK)


async def test_zero_tool_bridge_discovers_both_pages():
    proxy = build_proxy({"command": sys.executable, "args": [str(FIXTURE)]})
    async with Client(proxy) as client:
        assert await client.list_tools() == []
        assert [str(item.uri) for item in await client.list_resources()] == [
            "research://papers/winds/abstract",
            "research://papers/tides/abstract",
        ]


async def test_prompts_only_bridge_stays_usable_when_resource_listing_is_requested():
    proxy = build_proxy({"command": sys.executable, "args": [str(FIXTURE), "prompts"]})
    async with Client(proxy) as client:
        assert await client.list_resources() == []
        assert [item.name for item in await client.list_prompts()] == ["review"]
        prompt = await client.get_prompt("review", {"paper": "tides"})
        assert prompt.messages[0].content.text == "Review tides."


async def test_bridge_discovers_templates_even_after_prompt_listing():
    proxy = build_proxy({"command": sys.executable, "args": [str(FIXTURE), "templates"]})
    async with Client(proxy) as client:
        assert await client.list_prompts() == []
        assert [item.uri_template for item in await client.list_resource_templates()] == [
            "research://papers/{paper}/passages/{section}"
        ]
        preview = await client.read_resource("research://papers/tides/passages/dawn")
        assert preview[0].text == "Tidal measurements at dawn."


@pytest.fixture
def library_members():
    with TestClient(app) as client:
        admin = {**LOOPBACK, "authorization": f"Bearer {mint_token('control')}"}
        original = client.get("/api/settings", headers=admin).json()["control_plane_auth"]
        assert client.patch(
            "/api/settings", headers=admin, json={"control_plane_auth": "always"}
        ).status_code == 200
        users = []
        try:
            headers = []
            for name in ("Library owner", "Other library owner"):
                user = client.post(
                    "/api/users", headers=admin,
                    json={"name": name, "role": "member", "local_runners": True},
                )
                assert user.status_code == 201, user.text
                user_id = user.json()["id"]
                users.append(user_id)
                credential = client.post(f"/api/users/{user_id}/credentials", headers=admin)
                assert credential.status_code == 201, credential.text
                headers.append({**LOOPBACK, "authorization": f"Bearer {credential.json()['token']}"})
            yield client, *headers
        finally:
            for user_id in users:
                client.delete(f"/api/users/{user_id}", headers=admin)
            client.patch("/api/settings", headers=admin, json={"control_plane_auth": original})


def test_owner_may_request_preview_and_other_owner_sees_unknown_server(library_members):
    client, owner, other = library_members
    created = client.post(
        "/api/servers", json={"name": "Private library", "command": "echo"}, headers=owner
    )
    assert created.status_code == 201, created.text
    path = f"/api/servers/{created.json()['id']}"
    read = {"uri": "research://papers/tides/abstract"}
    try:
        assert client.post(f"{path}/library/read", json=read, headers=other).json() == {
            "detail": "server not found"
        }
        assert client.post(f"{path}/library/read", json=read, headers=owner).status_code == 409
    finally:
        client.delete(path, headers=owner)
