"""Execute the operator-mounted blueprint through the same endpoints an author uses."""

import hashlib
import json

import pytest
from app import db
from app.config import get_settings
from app.main import app
from conftest import LOOPBACK
from fastapi.testclient import TestClient

PLUGINS = "/api/settings/plugins"
BLUEPRINTS = "/api/blueprints"
PACKAGE = "org.example/handbook"
PREVIEW = f"{BLUEPRINTS}/org.example/studio/preview"
SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}},
    "required": ["title"],
}


@pytest.fixture
def install(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)

    def mount(
        *,
        name="handbook",
        namespace="org.example",
        worker="raise SystemExit",
        contributions=None,
        requires=None,
        grants=None,
        runtime="python",
    ):
        manifest = {
            "manifestVersion": 1,
            "hostApi": "^1.0.0",
            "id": namespace,
            "name": name,
            "version": "1.0.0",
            "requires": requires or {},
            "requests": grants or [],
            "worker": {"runtime": runtime, "source": worker},
            "contributes": contributions
            if contributions is not None
            else [
                {"id": "studio", "point": "server.blueprint@1", "inputSchema": SCHEMA}
            ],
        }
        path = tmp_path / "plugins" / namespace / (name + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(manifest))
        return path

    return mount


@pytest.fixture
def client(install, monkeypatch):
    monkeypatch.setattr(db, "_engine", None)
    with TestClient(app, headers=LOOPBACK, raise_server_exceptions=False) as client:
        yield client


def test_review_includes_exact_executable_bytes_and_grants(client, install):
    path = install(grants=["server.name"])
    assert client.get(PLUGINS).json() == [
        {
            "namespace": "org.example",
            "name": "handbook",
            "version": "1.0.0",
            "digest": hashlib.sha256(path.read_bytes()).hexdigest(),
            "grants": ["server.name"],
            "enabled": False,
        }
    ]


def approve(client, package=PACKAGE):
    row = next(
        r
        for r in client.get(PLUGINS).json()
        if f"{r['namespace']}/{r['name']}" == package
    )
    return client.put(
        f"{PLUGINS}/{package}/approval",
        json={
            "digest": row["digest"],
            "grants": row["grants"],
        },
    )


def test_only_approved_blueprint_schema_is_discoverable(client, install):
    path = install()
    assert approve(client).status_code == 204
    assert client.get(BLUEPRINTS).json() == [
        {"id": "org.example/studio", "inputSchema": SCHEMA}
    ]
    path.write_text(path.read_text() + "\n")
    assert client.get(BLUEPRINTS).json() == []


def author(handler='return plan(request["params"]["input"]["title"])'):
    from pathlib import Path
    from textwrap import dedent, indent

    peer = (Path(__file__).parents[1] / "sdk/tests/blueprints/author.py").read_text()
    return (
        peer
        + "\ndef handle(request):\n"
        + indent(dedent(handler).strip(), "    ")
        + "\nserve(handle)\n"
    )


def test_preview_negotiates_and_returns_worker_plan(client, install):
    install(worker=author())
    approve(client).raise_for_status()
    response = client.post(PREVIEW, json={"input": {"title": "sample"}})
    assert response.json() == {
        "title": "SAMPLE",
        "tools": ["search"],
        "resources": [],
        "prompts": [],
    }


def test_invalid_input_identifies_the_field_before_dispatch(client, install):
    install()
    approve(client).raise_for_status()
    response = client.post(PREVIEW, json={"input": {"title": 71}})
    assert (response.status_code, response.json()["detail"]) == (
        422,
        {"field": "title", "code": "expected_string"},
    )


def test_crashing_author_is_isolated_and_error_is_sanitized(client, install):
    install(worker="raise RuntimeError('secret-fixture')")
    install(namespace="net.other", worker=author())
    approve(client).raise_for_status()
    approve(client, "net.other/handbook").raise_for_status()
    response = client.post(PREVIEW, json={"input": {"title": "ok"}})
    assert response.status_code == 502
    assert response.json() == {"detail": "Authoring worker failed"}
    other = client.post(
        f"{BLUEPRINTS}/net.other/studio/preview", json={"input": {"title": "ok"}}
    )
    assert other.json()["title"] == "OK"


def test_handshake_deadline_ends_the_worker(client, install):
    install(worker="import time; time.sleep(6)\n" + author())
    approve(client).raise_for_status()
    response = client.post(PREVIEW, json={"input": {"title": "slow"}})
    assert response.status_code == 504
    assert response.json() == {"detail": "Authoring deadline exceeded"}


def test_duplicate_ids_reject_the_whole_package(client, install):
    item = {"id": "studio", "point": "server.blueprint@1", "inputSchema": SCHEMA}
    install(contributions=[item, {**item, "id": "sibling"}, item])
    response = approve(client)
    assert response.status_code == 409
    assert client.get(BLUEPRINTS).json() == []


def test_cycle_reports_dependency_chain_without_enabling(client, install):
    install(requires={"net.other/index": "1.0.0"})
    install(namespace="net.other", name="index", requires={PACKAGE: "1.0.0"})
    response = approve(client)
    assert response.status_code == 409
    assert (
        response.json()["detail"]
        == "Dependency cycle: org.example/handbook -> net.other/index -> org.example/handbook"
    )
    assert client.get(BLUEPRINTS).json() == []


def test_incompatible_dependency_preserves_approved_catalog(client, install):
    install(name="index", namespace="net.other")
    approve(client, "net.other/index").raise_for_status()
    install(requires={"net.other/index": "2.0.0"})
    response = approve(client)
    assert response.status_code == 409
    assert "org.example/handbook -> net.other/index@2.0.0" in response.json()["detail"]
    assert [b["id"] for b in client.get(BLUEPRINTS).json()] == ["net.other/studio"]


def test_disabling_a_required_package_hides_its_dependent(client, install):
    install(name="index", namespace="net.other")
    install(requires={"net.other/index": "1.0.0"})
    approve(client, "net.other/index").raise_for_status()
    approve(client).raise_for_status()
    assert len(client.get(BLUEPRINTS).json()) == 2
    client.delete(f"{PLUGINS}/net.other/index/approval").raise_for_status()
    assert client.post(PREVIEW, json={"input": {"title": "gone"}}).status_code == 404


def service_author(handle_expression):
    return author(
        f"""
        handle = {handle_expression}
        print(json.dumps({{"jsonrpc":"2.0", "id":"read", "method":"service.read",
                          "params":{{"handle":handle}}}}), flush=True)
        return plan(json.loads(sys.stdin.readline())["result"])
""",
    )


def test_service_handle_reads_only_the_selected_server_name(client, install):
    from conftest import create_server

    server = create_server(client, name="Selected handbook")
    install(
        worker=service_author('request["params"]["handles"]["server.name"]'),
        grants=["server.name"],
    )
    approve(client).raise_for_status()
    response = client.post(
        PREVIEW, json={"input": {"title": "ok"}, "target": server["id"]}
    )
    assert response.status_code == 200
    assert response.json()["title"] == "SELECTED HANDBOOK"


def test_busy_contribution_leaves_another_preview_available(client, install, tmp_path):
    import time
    from concurrent.futures import ThreadPoolExecutor

    pause = f"""
import os, time
from pathlib import Path
root = Path({str(tmp_path)!r})
(root / f'active-{{os.getpid()}}').touch()
until = time.monotonic() + 3
while not (root / 'release').exists() and time.monotonic() < until:
    time.sleep(.01)
"""
    install(worker=pause + author())
    install(namespace="net.other", worker=author())
    approve(client).raise_for_status()
    approve(client, "net.other/handbook").raise_for_status()
    payload = {"input": {"title": "ready"}}
    with ThreadPoolExecutor(4) as pool:
        inflight = [pool.submit(client.post, PREVIEW, json=payload) for _ in range(4)]
        try:
            until = time.monotonic() + 3
            while len(list(tmp_path.glob("active-*"))) < 4:
                assert time.monotonic() < until, "Workers did not reach fixture barrier"
                time.sleep(0.01)
            assert client.post(PREVIEW, json=payload).status_code == 429
            assert (
                client.post(
                    f"{BLUEPRINTS}/net.other/studio/preview", json=payload
                ).status_code
                == 200
            )
        finally:
            (tmp_path / "release").touch()
        assert all(f.result().status_code == 200 for f in inflight)


def test_restored_conflicting_pin_never_shadows_another_contribution(client, install):
    original = install()
    saved = original.read_bytes()
    approve(client).raise_for_status()
    original.unlink()
    install(name="second")
    approve(client, "org.example/second").raise_for_status()
    original.write_bytes(saved)
    assert client.get(BLUEPRINTS).json() == []


def test_author_validation_returns_only_declared_field_and_stable_code(client, install):
    worker = author(
        'return {"error": {"code":-32602, "message":"secret-fixture", "data":{"field":"title"}}}'
    )
    install(worker=worker)
    approve(client).raise_for_status()
    response = client.post(PREVIEW, json={"input": {"title": "reserved"}})
    assert response.status_code == 422
    assert response.json() == {"detail": {"field": "title", "code": "invalid_value"}}


def test_service_refuses_worker_supplied_server_id(client, install):
    from conftest import create_server

    server = create_server(client, name="Private handbook")
    install(worker=service_author(repr(server["id"])), grants=["server.name"])
    approve(client).raise_for_status()
    response = client.post(
        PREVIEW, json={"input": {"title": "ignored"}, "target": server["id"]}
    )
    assert (response.status_code, response.json()) == (
        403,
        {"detail": "Invalid service handle"},
    )


def test_another_member_cannot_bind_the_target(client, install):
    from conftest import create_server, mint_token

    admin = {"Authorization": "Bearer " + mint_token("control")}
    server = create_server(client, name="Admin handbook")
    install(worker=author(), grants=["server.name"])
    approve(client).raise_for_status()
    client.patch(
        "/api/settings", headers=admin, json={"control_plane_auth": "always"}
    ).raise_for_status()
    try:
        member = client.post(
            "/api/users", headers=admin, json={"name": "Reader", "role": "member"}
        ).json()
        login = client.post(
            f"/api/users/{member['id']}/credentials", headers=admin
        ).json()["token"]
        response = client.post(
            PREVIEW,
            headers={"Authorization": "Bearer " + login},
            json={"input": {"title": "ok"}, "target": server["id"]},
        )
        assert response.status_code == 404
    finally:
        client.patch(
            "/api/settings", headers=admin, json={"control_plane_auth": "auto"}
        ).raise_for_status()


def test_oversized_author_input_is_refused_before_worker_startup(client, install):
    install()
    approve(client).raise_for_status()
    response = client.post(PREVIEW, json={"input": {"title": "x" * (1024 * 1024)}})
    assert (response.status_code, response.json()) == (
        413,
        {"detail": "Preview frame too large"},
    )


def test_unrelated_package_can_enable_during_a_mount_collision(client, install):
    first = install()
    saved = first.read_bytes()
    approve(client).raise_for_status()
    first.unlink()
    install(name="second")
    approve(client, "org.example/second").raise_for_status()
    first.write_bytes(saved)
    install(namespace="net.other")
    assert approve(client, "net.other/handbook").status_code == 204
    assert [b["id"] for b in client.get(BLUEPRINTS).json()] == ["net.other/studio"]


def test_timed_out_handshake_notifies_the_author_before_reaping(
    client, install, tmp_path
):
    marker = str(tmp_path / "cancelled")
    worker = f"""
import json, sys
from pathlib import Path
marker = Path({marker!r})
if not marker.exists():
    init = json.loads(sys.stdin.readline())
    cancel = json.loads(sys.stdin.readline())
    if cancel["method"] == "cancel" and cancel["params"]["id"] == init["id"]:
        marker.touch()
    sys.exit()
""" + author()
    install(worker=worker)
    approve(client).raise_for_status()
    payload = {"input": {"title": "recovered"}}
    assert client.post(PREVIEW, json=payload).status_code == 504
    assert client.post(PREVIEW, json=payload).status_code == 200


def test_dispatch_deadline_is_enforced_after_successful_negotiation(client, install):
    install(worker=author("import time\ntime.sleep(16)\nreturn plan('late')"))
    approve(client).raise_for_status()
    response = client.post(PREVIEW, json={"input": {"title": "late"}})
    assert (response.status_code, response.json()) == (
        504,
        {"detail": "Authoring deadline exceeded"},
    )


def test_revoked_grant_cannot_redeem_an_inflight_handle(client, install, tmp_path):
    import time
    from concurrent.futures import ThreadPoolExecutor

    from conftest import create_server

    target = create_server(client, name="Paused preview")
    marker = tmp_path / "requested"
    release = tmp_path / "release-read"
    worker = author(f"""
        from pathlib import Path
        import time
        handle = request["params"]["handles"]["server.name"]
        Path({str(marker)!r}).touch()
        while not Path({str(release)!r}).exists():
            time.sleep(.01)
        print(json.dumps({{"jsonrpc":"2.0","id":"r","method":"service.read","params":{{"handle":handle}}}}), flush=True)
        return plan(json.loads(sys.stdin.readline())["result"])
    """)
    install(worker=worker, grants=["server.name"])
    approve(client).raise_for_status()
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(
            client.post,
            PREVIEW,
            json={"input": {"title": "ok"}, "target": target["id"]},
        )
        try:
            until = time.monotonic() + 5
            while not marker.exists():
                assert time.monotonic() < until
                time.sleep(0.01)
            client.delete(f"{PLUGINS}/{PACKAGE}/approval").raise_for_status()
        finally:
            release.touch()
        assert result.result().status_code == 409


@pytest.mark.parametrize(
    "version,reply_id", [("blueprint/2", "init"), ("blueprint/1", "other")]
)
def test_incompatible_or_uncorrelated_hello_cannot_dispatch(
    client, install, version, reply_id
):
    worker = f"""
import json, sys
for line in sys.stdin:
    request = json.loads(line)
    if request["method"] == "initialize":
        reply = {{"id": {reply_id!r}, "result": {{"version": {version!r}}}}}
    elif request["method"] == "dispatch":
        reply = {{"id": request["id"], "result": {{"title":"unexpected", "tools":[], "resources":[], "prompts":[]}}}}
    else:
        break
    print(json.dumps({{"jsonrpc":"2.0", **reply}}), flush=True)
"""
    install(worker=worker)
    approve(client).raise_for_status()
    response = client.post(PREVIEW, json={"input": {"title": "version"}})
    assert (response.status_code, response.json()) == (
        502,
        {"detail": "Authoring worker failed"},
    )


def test_policy_and_blueprint_may_share_a_contribution_name(client, install):
    blueprint = install()
    assert approve(client).status_code == 204

    def mount_policy(name):
        manifest = {
            "manifestVersion": 1,
            "hostApi": "^1.0.0",
            "id": "org.example",
            "name": name,
            "version": "1.0.0",
            "requests": [],
            "requires": {},
            "contributes": [
                {"id": "studio", "point": "tool.policy@1", "deny": ["write"]}
            ],
        }
        blueprint.with_name(name + ".json").write_text(json.dumps(manifest))

    mount_policy("policy")
    assert approve(client, "org.example/policy").status_code == 204
    mount_policy("second-policy")
    assert approve(client, "org.example/second-policy").status_code == 409
    assert client.get(BLUEPRINTS).json() == [
        {"id": "org.example/studio", "inputSchema": SCHEMA}
    ]
