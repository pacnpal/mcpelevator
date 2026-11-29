"""Drive the host through its authorized API, with a controlled HTTP MCP peer."""

import base64
import hashlib
import json
from types import SimpleNamespace

import httpx2
import pytest
import test_direct_diagnosis

operator = test_direct_diagnosis.operator

ROOT = "skill://lab/review/SKILL.md"
GUIDE = "skill://lab/review/units.bin"


@pytest.fixture
def catalog(operator, monkeypatch):
    client, sid, path = operator
    peer = SimpleNamespace(
        guide=b"\x00\xff\r\n",
        dynamic=False,
        override=None,
        contents=None,
        description="Unit guide",
        reads=[],
    )
    unit = SimpleNamespace(
        host="127.0.0.1",
        port=49321,
        state="running",
        proc=object(),
        config_hash=client.get(path).json()["config_hash"],
    )
    client.app.state.supervisor.units[sid] = unit

    async def respond(transport, request):
        message = json.loads(await request.aread())
        method = message["method"]
        files = {
            ROOT: b"---\nname: review\ndescription: Unit guide\n---\nRead units.\n",
            GUIDE: peer.guide,
        }
        entry = {
            "uri": ROOT,
            "frontmatter": {"name": "review", "description": peer.description},
            "resources": "dynamic"
            if peer.dynamic
            else [
                {
                    "uri": uri,
                    "size": len(data),
                    "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                }
                for uri, data in files.items()
            ],
        }
        if getattr(peer, "size", None):
            entry["resources"][1]["size"] = peer.size
        if method == "server/discover":
            result = {
                "supportedVersions": ["2026-07-28"],
                "capabilities": {
                    "resources": {},
                    "extensions": {"io.modelcontextprotocol/skills": {}},
                },
            }
        elif method == "skills/list":
            result = {"skills": [entry]}
        elif method == "skills/get":
            result = {"skill": entry}
        elif method == "resources/read":
            uri = message["params"]["uri"]
            peer.reads.append(uri)
            data = peer.override if peer.override is not None else files[uri]
            result = {
                "contents": peer.contents
                if peer.contents is not None
                else [{"uri": uri, "blob": base64.b64encode(data).decode()}]
            }
        else:
            raise AssertionError(method)
        result.update(resultType="complete", ttlMs=0, cacheScope="private")
        return httpx2.Response(
            200, json={"jsonrpc": "2.0", "id": message["id"], "result": result}
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    try:
        yield client, path + "/library/skills", peer
    finally:
        client.app.state.supervisor.units.pop(sid)


def test_owner_browses_live_manifest_without_any_file_reads(catalog):
    client, path, peer = catalog
    response = client.get(path)
    assert response.status_code == 200, response.text
    assert response.json()["skills"][0]["resources"][1]["uri"] == GUIDE
    assert response.json()["protocol"] == "2026-07-28"
    assert peer.reads == []


def test_inspect_root_then_preview_one_binary_file(catalog):
    client, path, peer = catalog
    entry = client.post(path + "/inspect", json={"uri": ROOT})
    assert entry.status_code == 200, entry.text
    preview = client.post(
        path + "/read",
        json={
            "uri": ROOT,
            "file": GUIDE,
            "revision": entry.json()["revision"],
        },
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["blob"] == "AP8NCg=="
    assert peer.reads == [GUIDE]


@pytest.mark.parametrize("changed", [b"same", b"longer"])
def test_manifest_mismatch_withholds_file(catalog, changed):
    client, path, peer = catalog
    revision = client.post(path + "/inspect", json={"uri": ROOT}).json()["revision"]
    peer.override = changed
    response = client.post(
        path + "/read", json={"uri": ROOT, "file": GUIDE, "revision": revision}
    )
    assert response.status_code == 409
    assert GUIDE in response.json()["detail"]


def test_loading_requires_approval_of_current_supporting_files(catalog):
    client, path, peer = catalog
    root = {"uri": ROOT}
    revision = client.post(path + "/inspect", json=root).json()["revision"]
    assert client.post(path + "/load", json=root).status_code == 409
    assert (
        client.post(path + "/approve", json={**root, "revision": revision}).status_code
        == 200
    )
    loaded = client.post(path + "/load", json=root)
    assert loaded.status_code == 200, loaded.text
    assert base64.b64decode(loaded.json()["blob"]).endswith(b"Read units.\n")
    peer.guide = b"different units"
    stale = client.post(path + "/load", json=root)
    assert stale.status_code == 409
    assert GUIDE in stale.json()["detail"]
    assert (
        client.post(path + "/approve", json={**root, "revision": revision}).status_code
        == 409
    )


def test_discovering_dynamic_revokes_previous_static_approval(catalog):
    client, path, peer = catalog
    root = {"uri": ROOT}
    revision = client.post(path + "/inspect", json=root).json()["revision"]
    assert client.post(
        path + "/approve", json={**root, "revision": revision}
    ).is_success
    peer.dynamic = True
    assert client.get(path).json()["skills"][0]["resources"] == "dynamic"
    peer.dynamic = False
    assert client.post(path + "/load", json=root).status_code == 409


def test_verified_root_frontmatter_must_match_what_user_approved(catalog):
    client, path, peer = catalog
    peer.description = "Different instructions"
    root = {"uri": ROOT}
    revision = client.post(path + "/inspect", json=root).json()["revision"]
    assert client.post(
        path + "/approve", json={**root, "revision": revision}
    ).is_success
    assert client.post(path + "/load", json=root).status_code == 409


def test_dynamic_root_allows_read_only_preview(catalog):
    client, path, peer = catalog
    peer.dynamic = True
    response = client.post(path + "/read", json={"uri": ROOT, "file": ROOT})
    assert response.status_code == 200, response.text
    assert base64.b64decode(response.json()["blob"]).endswith(b"Read units.\n")
    assert client.post(path + "/load", json={"uri": ROOT}).status_code == 409


def test_failed_supporting_preview_revokes_only_that_callers_approval(catalog):
    from conftest import mint_token

    client, path, peer = catalog
    root = {"uri": ROOT}
    revision = client.post(path + "/inspect", json=root).json()["revision"]
    assert client.post(
        path + "/approve", json={**root, "revision": revision}
    ).is_success
    other = {"authorization": "Bearer " + mint_token("control")}
    assert client.post(path + "/load", json=root, headers=other).status_code == 409
    peer.override = b"Corrupt guide"
    assert (
        client.post(
            path + "/read", json={**root, "file": GUIDE, "revision": revision}
        ).status_code
        == 409
    )
    peer.override = None
    assert client.post(path + "/load", json=root).status_code == 409


def test_review_from_another_credential_cannot_be_used_for_approval(catalog):
    from conftest import mint_token

    client, path, _ = catalog
    root = {"uri": ROOT}
    revision = client.post(path + "/inspect", json=root).json()["revision"]
    other = {"authorization": "Bearer " + mint_token("control")}
    response = client.post(
        path + "/approve", json={**root, "revision": revision}, headers=other
    )
    assert response.status_code == 409


def test_loading_oversize_manifest_is_refused_before_reading(catalog):
    client, path, peer = catalog
    peer.size = 16 * 1024 * 1024
    result = client.post(path + "/inspect", json={"uri": ROOT})
    assert result.status_code == 413
    assert peer.reads == []


def test_inspection_refuses_a_previous_running_configuration(catalog, operator):
    client, path, _ = catalog
    _, sid, _ = operator
    client.app.state.supervisor.units[sid].config_hash = "previous-configuration"
    response = client.post(path + "/inspect", json={"uri": ROOT})
    assert response.status_code == 404, response.text


@pytest.mark.parametrize(
    ("failure", "status"),
    [("multiple blocks", 502), ("oversize", 413), ("invalid base64", 502)],
)
def test_unverifiable_supporting_file_requires_new_approval(catalog, failure, status):
    client, path, peer = catalog
    root = {"uri": ROOT}
    revision = client.post(path + "/inspect", json=root).json()["revision"]
    assert client.post(
        path + "/approve", json={**root, "revision": revision}
    ).is_success
    read = {**root, "revision": revision}
    assert (
        client.post(
            path + "/read", json={**read, "file": "skill://lab/review/missing"}
        ).status_code
        == 422
    )
    assert client.post(path + "/load", json=root).is_success
    if failure == "multiple blocks":
        peer.contents = [{"uri": GUIDE, "text": "one"}, {"uri": GUIDE, "text": "two"}]
    elif failure == "invalid base64":
        peer.contents = [{"uri": GUIDE, "blob": "invalid!"}]
    else:
        peer.override = bytes(16 * 1024 * 1024 + 1)
    assert (
        client.post(path + "/read", json={**read, "file": GUIDE}).status_code == status
    )
    peer.override = peer.contents = None
    assert client.post(path + "/load", json=root).status_code == 409
