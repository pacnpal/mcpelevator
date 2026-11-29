"""Publish the externally packed Research Shelf through the public gateway."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

from app.config import get_settings
from app.main import app
from conftest import LOOPBACK

PACKAGE = "org.mcpelevator/research-shelf"
API = f"/api/blueprints/{PACKAGE}"
PLUGINS = "/api/settings/plugins"
BACKEND = Path(__file__).resolve().parents[1]
SDK = BACKEND / "sdk"
EXAMPLE = SDK / "examples/research-shelf"


@pytest.fixture(scope="module")
def sdk_cli(tmp_path_factory):
    external = tmp_path_factory.mktemp("research-shelf-author")
    subprocess.run(
        ["uv", "build", "--offline", "--wheel", SDK, "-o", external],
        cwd=external, check=True,
    )
    env = {**os.environ, "UV_CACHE_DIR": str(external / "cache")}
    venv = external / "env"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", venv], check=True)
    subprocess.run(
        ["uv", "pip", "install", "--offline", "--python", venv / "bin/python",
         next(external.glob("*.whl"))],
        cwd=external, env=env, check=True,
    )
    return venv / "bin/mcpe-recipe"


@pytest.fixture
def mounted(tmp_path, sdk_cli):
    mount = tmp_path / "plugins" / f"{PACKAGE}.json"
    mount.parent.mkdir(parents=True)
    with mount.open("wb") as bundle:
        subprocess.run(
            [sdk_cli, "pack-blueprint", EXAMPLE / "manifest.json", EXAMPLE / "plugin.py"],
            cwd=tmp_path,
            stdout=bundle,
            check=True,
        )
    return tmp_path


def approve(gateway, headers=None):
    review = gateway.get(PLUGINS, headers=headers).raise_for_status().json()[0]
    gateway.put(
        f"{PLUGINS}/{PACKAGE}/approval", headers=headers,
        json={key: review[key] for key in ("digest", "grants")},
    ).raise_for_status()


@pytest.fixture
def gateway(mounted, monkeypatch):
    monkeypatch.setattr("app.db._engine", None)
    monkeypatch.setattr(get_settings(), "data_dir", mounted)
    with TestClient(app, headers=LOOPBACK) as client:
        approve(client)
        yield client


def preview(gateway, collection, headers=None):
    return gateway.post(
        f"{API}/preview", json={"input": {"collection": collection}}, headers=headers
    ).raise_for_status().json()


def test_blueprint_previews_only_the_selected_collection(gateway):
    assert preview(gateway, "coast")["resources"] == [
        "research://coast/winds/passages/dawn",
        "research://coast/tides/passages/dawn",
    ]


def publish(gateway, collection, headers=None):
    plan = preview(gateway, collection, headers)
    return gateway.post(
        f"{API}/commit", json={"preview_id": plan["preview_id"]}, headers=headers
    ).raise_for_status().json()


async def test_stock_client_reopens_the_selected_duplicate_title(gateway, tmp_path):
    shelf = publish(gateway, "coast")
    runtime = BACKEND / "app/plugins/publication_runtime.py"
    published = StdioServerParameters(
        command=sys.executable,
        args=[
            "-I", str(runtime), str(get_settings().resolved_db_path),
            shelf["id"], shelf["revision"],
        ],
        cwd=tmp_path,
    )
    async with stdio_client(published) as (read, write), ClientSession(read, write) as client:
        await client.initialize()
        result = await client.call_tool("find_papers", {"query": "Coastal observations"})
        assert not result.is_error, result.content
        links = [block for block in result.content if block.type == "resource_link"]
        assert [(link.title, str(link.uri)) for link in links] == [
            ("Coastal observations", "research://coast/winds/passages/dawn"),
            ("Coastal observations", "research://coast/tides/passages/dawn"),
        ]
        selected = links[1]
        assert "Bea Silva" in selected.description
        assert any(
            block.type == "text" and "Bea Silva" in block.text and str(selected.uri) in block.text
            for block in result.content
        )
        passage = await client.read_resource(selected.uri)
        assert passage.contents[0].text == "Tidal measurements at dawn."


def test_preview_reports_observable_workspace_facts(gateway):
    plan = preview(gateway, "inland")
    assert plan.get("workspace") == {
        "target": {"id": "inland", "label": "Inland collection", "revision": "unknown"},
        "execution": {"location": "gateway", "native_target": "unknown"},
    }


def test_shelf_review_keeps_workspace_and_attached_pack_pin(gateway, mounted, sdk_cli):
    from test_blueprints import approve as approve_package

    example = SDK / "examples/shift-checklist"
    manifest = json.loads((example / "manifest.json").read_text())
    manifest["requires"] = {PACKAGE: "1.0.0"}
    manifest["contributes"][0].update(target=PACKAGE, tools=["find_papers"])
    authored = mounted / "pack.json"
    authored.write_text(json.dumps(manifest))
    pack = "org.shift/checklist"
    bundle = mounted / "plugins" / f"{pack}.json"
    bundle.parent.mkdir()
    bundle.write_bytes(subprocess.check_output(
        [sdk_cli, "pack-skills", authored, example / "guide.md"], cwd=mounted
    ))
    approve_package(gateway, pack).raise_for_status()

    review = preview(gateway, "coast")
    assert [(skill["origin"], skill["tools"]) for skill in review["skills"]] == [
        (pack, ["find_papers"]),
    ]
    assert review["workspace"]["target"]["id"] == "coast"
    receipt = gateway.post(
        f"{API}/commit", json={"preview_id": review["preview_id"]}
    ).raise_for_status().json()
    bundle.write_bytes(bundle.read_bytes() + b"\n")
    approve_package(gateway, pack).raise_for_status()
    definition = gateway.get(f"{API}/servers/{receipt['id']}").raise_for_status().json()
    assert definition["missing_dependencies"] == [pack]


ADMIN = {"Authorization": "Bearer fixture-admin"}


@pytest.fixture
def live_gateway(mounted):
    """Use the actual managed bridge and data-plane listeners when sockets are available."""
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", 0))
        except PermissionError:
            pytest.skip("the sandbox denies loopback bind")
    import httpx2

    origin_file = mounted / "origin"
    env = {
        **os.environ,
        "PYTHONPATH": str(BACKEND),
        "MCPE_DATA_DIR": str(mounted),
        "MCPE_ADMIN_TOKEN": "fixture-admin",
    }
    with subprocess.Popen(
        [sys.executable, SDK / "tests/blueprints/gateway.py", origin_file],
        cwd=mounted, env=env,
    ) as app_process:
        try:
            deadline = time.monotonic() + 20
            while not origin_file.exists() or not (origin := origin_file.read_text()):
                assert time.monotonic() < deadline and app_process.poll() is None
                time.sleep(0.05)
            with httpx2.Client(base_url=origin, timeout=20) as client:
                approve(client, ADMIN)
                client.patch(
                    "/api/settings", headers=ADMIN,
                    json={"control_plane_auth": "always", "default_auth_provider": "bearer"},
                ).raise_for_status()
                yield origin, client
        finally:
            app_process.terminate()
            app_process.wait(timeout=20)


def member(gateway, name):
    user = gateway.post(
        "/api/users", headers=ADMIN, json={"name": name, "role": "member"},
    ).raise_for_status().json()
    token = gateway.post(
        f"/api/users/{user['id']}/credentials", headers=ADMIN,
    ).raise_for_status().json()["token"]
    return user["id"], {"Authorization": f"Bearer {token}"}


def data_token(gateway, scope, owner):
    token = gateway.post(
        "/api/tokens", headers=owner, json={"scope": scope, "name": "Research client"},
    ).raise_for_status().json()["token"]
    return {"Authorization": f"Bearer {token}"}


def enable(gateway, server_id, owner):
    path = f"/api/servers/{server_id}"
    gateway.post(f"{path}/enable", headers=owner).raise_for_status()
    deadline = time.monotonic() + 45
    while (detail := gateway.get(path, headers=owner).raise_for_status().json())["state"] != "running":
        assert not detail["last_error"] and time.monotonic() < deadline, detail
        time.sleep(0.1)
    return path


@asynccontextmanager
async def stock_client(url, headers):
    import httpx2

    async with (
        httpx2.AsyncClient(headers=headers, timeout=20) as http,
        streamable_http_client(url, http_client=http) as (read, write),
        ClientSession(read, write) as client,
    ):
        await client.initialize()
        yield client


def test_managed_preview_handle_cannot_move_to_a_new_owner(live_gateway):
    _, gateway = live_gateway
    _, owner = member(gateway, "Coast owner")
    other_id, other = member(gateway, "Inland owner")
    shelf = publish(gateway, "coast", owner)
    path = enable(gateway, shelf["id"], owner)
    result = gateway.post(
        f"{path}/tools/find_papers/call", headers=owner,
        json={"arguments": {"query": "Bea Silva"}},
    ).raise_for_status().json()
    link, = [item for item in result["content"] if item["type"] == "resource_link"]
    artifact = link["artifact"]
    assert artifact["kind"] == "preview"
    payload = {"handle": artifact["handle"]}
    read = f"{path}/library/read"
    preview = gateway.post(read, headers=owner, json=payload).raise_for_status().json()
    assert preview["contents"][0]["text"] == "Tidal measurements at dawn."

    gateway.patch(path, headers=ADMIN, json={"owner_id": other_id}).raise_for_status()
    gateway.get(path, headers=other).raise_for_status()
    denied = gateway.post(read, headers=other, json=payload)
    assert denied.status_code == 404
    assert denied.json() == {"detail": "resource unavailable"}


def test_stock_client_reaches_two_collections_directly_and_through_group(live_gateway):
    origin, gateway = live_gateway
    _, coast_owner = member(gateway, "Coast owner")
    _, inland_owner = member(gateway, "Inland owner")
    coast = publish(gateway, "coast", coast_owner)
    inland = publish(gateway, "inland", inland_owner)
    second_coast = publish(gateway, "coast", inland_owner)
    assert coast["slug"] != second_coast["slug"]
    members = ((coast, coast_owner), (inland, inland_owner), (second_coast, inland_owner))
    for shelf, owner in members:
        enable(gateway, shelf["id"], owner)
    direct = data_token(gateway, coast["id"], coast_owner)
    gateway.put(
        "/api/groups/shelves", headers=ADMIN,
        json={"members": [shelf["id"] for shelf, _ in members]},
    ).raise_for_status()
    group = data_token(gateway, "group:shelves", ADMIN)

    async def inspect():
        async with stock_client(f"{origin}/s/{coast['slug']}/mcp", direct) as client:
            result = await client.call_tool("find_papers", {"query": "Coastal observations"})
            assert not result.is_error, result.content
            links = [item for item in result.content if item.type == "resource_link"]
            assert [str(item.uri) for item in links] == [
                "research://coast/winds/passages/dawn",
                "research://coast/tides/passages/dawn",
            ]
            passage = await client.read_resource(links[1].uri)
            assert passage.contents[0].text == "Tidal measurements at dawn."
        async with stock_client(f"{origin}/g/shelves/mcp", group) as client:
            catalog = await client.list_resources()
            coast_uri = f"research://{coast['slug']}/coast/winds/passages/dawn"
            inland_uri = f"research://{inland['slug']}/inland/winds/passages/dawn"
            second_coast_uri = f"research://{second_coast['slug']}/coast/winds/passages/dawn"
            assert {str(item.uri) for item in catalog.resources} == {
                coast_uri, inland_uri, second_coast_uri,
                f"research://{coast['slug']}/coast/tides/passages/dawn",
                f"research://{second_coast['slug']}/coast/tides/passages/dawn",
            }
            for shelf, query, collection, passage in (
                (coast, "Ada Chen", "coast", "Wind measurements at dawn."),
                (inland, "Cora Shah", "inland", "Valley wind measurements at dawn."),
                (second_coast, "Ada Chen", "coast", "Wind measurements at dawn."),
            ):
                result = await client.call_tool(f"{shelf['slug']}_find_papers", {"query": query})
                citation, link = result.content
                assert link.type == "resource_link"
                assert (await client.read_resource(link.uri)).contents[0].text == passage
                uri = str(link.uri)
                prefix = f"mcpe-link://group.content/{shelf['id']}/"
                assert uri.startswith(prefix)
                assert uri.removeprefix(prefix).partition("/")[2] == (
                    f"research://{collection}/winds/passages/dawn"
                )
                assert citation.type == "text" and citation.text.splitlines()[-1] == uri

    asyncio.run(inspect())
