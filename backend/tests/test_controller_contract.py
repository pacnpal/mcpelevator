"""Offline compatibility and authorization for an independent provider on the installed SDK wire."""

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from app.plugins.blueprints import Installed, Package, Worker
from app.plugins.controller_contract import GRANTS, Outcome
from app.plugins.controllers import dispatch, validated_routes
from app.plugins.worker import IncompatibleHandshake
from pydantic import ValidationError

SDK = Path(__file__).resolve().parents[1] / "sdk"
FORM = {
    "point": "exposure.controller@1",
    "id": "inventory",
    "title": "Inventory manager",
    "fields": [],
    "modes": {"token": "Scoped token"},
}
PACKAGE = {
    "manifestVersion": 1,
    "hostApi": "^1.0.0",
    "id": "org.example",
    "name": "inventory",
    "version": "1.0.0",
    "requests": sorted(GRANTS),
    "requires": {},
    "contributes": [FORM],
}
RESULT = {"status": "ready", "message": "Verified", "state": {}, "endpoints": []}
PARAMS = {
    "action": "sync",
    "hostname": "published.example.test",
    "config": {},
    "credentials": {},
    "state": {},
    "registry": {},
    "targets": {},
    "approval": "",
}


@pytest.mark.parametrize("runtime", ["python", "typescript"])
@pytest.mark.parametrize("continuations", [False, True])
async def test_independent_author_contract(tmp_path, runtime, continuations):
    manifest = tmp_path / "manifest.json"
    form = {**FORM, "continuationVersion": 1} if continuations else FORM
    manifest.write_text(json.dumps({**PACKAGE, "contributes": [form]}))
    params = {**PARAMS, "continuation": ""} if continuations else PARAMS
    if runtime == "python":
        source = tmp_path / "plugin.py"
        source.write_text("def reconcile(" + ", ".join(params) + "):\n    return " + repr(RESULT))
        cmd = [sys.executable, "-c", "from mcpe_recipe.cli import main; main()"]
    else:
        source = tmp_path / "plugin.mts"
        source.write_text(
            "function reconcile(request) {return " + json.dumps(RESULT) + ";}"
        )
        cmd = [shutil.which("node"), str(SDK / "cli.mjs")]
    artifact = await asyncio.to_thread(subprocess.check_output,
        [*cmd, "pack-blueprint", str(manifest), str(source)], cwd=SDK
    )
    item = Installed(Package.model_validate_json(artifact), "fixture")
    result = await dispatch(item, params)
    assert result.status == "ready" and result.message == "Verified"


async def test_old_worker_rejects_negotiation_before_receiving_bindings():
    old = Worker(
        runtime="python",
        source="""import json, sys
frame = json.loads(input())
print(json.dumps({"jsonrpc":"2.0","id":frame["id"],"result":{"version":"blueprint/1"}}), flush=True)
""",
    )
    item = Installed(
        Package.model_validate({**PACKAGE, "worker": old.model_dump()}), "fixture"
    )
    with pytest.raises(IncompatibleHandshake):
        await dispatch(item, {**PARAMS, "credentials": {"key": "fixture"}})


@pytest.mark.parametrize(
    "change",
    [
        {"requests": ["registry.read"]},
        {"worker": None},
        {"contributes": [{**FORM, "point": "exposure.controller@2"}]},
        {"requests": [*GRANTS, "undeclared.permission"]},
    ],
)
def test_unknown_contract_or_missing_grant_fails_closed(change):
    with pytest.raises(ValidationError):
        Package.model_validate(
            {**PACKAGE, "worker": {"runtime": "python", "source": "pass"}, **change}
        )


def test_route_contract_cannot_retarget_or_mount_the_control_plane():
    base = {"target": "one", "path": "/secure/s/first/mcp", "auth": "bearer"}
    registry = {"one": {"path": "/s/first/mcp", "generation": "v1"}}
    for fields in (
        {"target": "another"},
        {"path": "/api/s/first/mcp"},
        {"path": "/secure/s/other/mcp"},
    ):
        outcome = Outcome.model_validate({**RESULT, "endpoints": [{**base, **fields}]})
        with pytest.raises(ValueError):
            validated_routes(outcome, {"one": "token"}, registry)


@pytest.fixture
def ready_controller(monkeypatch):
    from types import SimpleNamespace
    from app.plugins import controllers

    route = {"/s/test/mcp": {"target": "server"}}
    recipe = {"client": {"url": "https://mcp.example.test"}}
    row = dict(revision="r1", digest="p1", boot=controllers.BOOT, registry=controllers.signature({}),
               status="ready", routes=route, recipes=recipe, targets={}, generations={}, config={},
               hostname="mcp.example.test", bindings={}, expires=0)
    item = SimpleNamespace(digest="p1", pin={"digest": "p1"}, package=SimpleNamespace(requests=[]))
    monkeypatch.setattr(controllers, "installed", lambda *_: (item, SimpleNamespace(interval=60, continuationVersion=None)))
    monkeypatch.setattr(controllers, "registry_view", lambda _: {})
    monkeypatch.setattr(controllers, "read", lambda *_: row.copy())
    monkeypatch.setattr(controllers, "store", lambda session, identity, new: row.update(new))
    return row, item


async def test_ready_probe_renews_existing_routes_and_drift_closes_them(ready_controller, monkeypatch):
    from app.plugins import controllers

    row, _ = ready_controller
    route, recipe = row["routes"], row["recipes"]
    status = "ready"

    async def probe(_, params):
        assert params["action"] == "preview"
        return Outcome(status=status, message="Inspected")
    monkeypatch.setattr(controllers, "dispatch", probe)
    await controllers.run("org.example/test", force=True)
    assert (row["routes"], row["recipes"]) == (route, recipe)
    assert row["expires"] > row["verified"] > 0
    status = "review"
    await controllers.run("org.example/test", force=True)
    assert row["status"] == "review" and not row["routes"] and not row["recipes"]


async def test_retry_resumes_from_checkpoint_and_preserves_issued_output(ready_controller, monkeypatch):
    from app import sealed
    from app.plugins import controllers

    row, item = ready_controller
    row["status"] = "pending"
    item.package.requests = ["credentials.bind"]
    checkpoint = {"provisioned": "resource-1"}
    received = []

    async def sync(_, params):
        received.append(params["state"])
        if not params["state"]:
            return Outcome(status="retry", message="Awaiting confirmation", state=checkpoint,
                           outputs={"issued": "test-output"})
        return Outcome(status="ready", message="Confirmed", state=checkpoint)

    monkeypatch.setattr(controllers, "dispatch", sync)
    await controllers.run("org.example/test", force=True)
    assert row["status"] == "retry" and row["attempts"] == 1 and row["next"] > 0
    assert not row["routes"] and not row["recipes"]
    assert sealed.unseal(row["outputs"]["issued"]) == "test-output"
    await controllers.run("org.example/test", force=True)
    assert received == [{}, checkpoint] and row["status"] == "ready"
    assert sealed.unseal(row["outputs"]["issued"]) == "test-output"


@pytest.fixture
def continuation_controller(tmp_path, monkeypatch):
    from app.config import get_settings
    from app.main import create_app
    from conftest import LOOPBACK
    from fastapi.testclient import TestClient

    monkeypatch.setattr("app.db._engine", None)
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    root = tmp_path / "plugins" / "org.example"
    root.mkdir(parents=True)
    (root / "inventory.json").write_text(json.dumps({
        **PACKAGE, "contributes": [{**FORM, "continuationVersion": 1}],
        "worker": {"runtime": "python", "source": "pass"},
    }))
    app = create_app()
    with TestClient(app, headers=LOOPBACK) as client:
        api = "/api/settings/plugins"
        item, = client.get(api).raise_for_status().json()
        control = api + "/org.example/inventory"
        client.put(control + "/approval", json={k: item[k] for k in ("digest", "grants")}).raise_for_status()
        client.put(control + "/controller", json={"hostname": "inventory.example", "targets": {}, "config": {}}).raise_for_status()
    return "org.example/inventory", TestClient(app, headers=LOOPBACK)


async def test_continuation_survives_restart_until_dispatched_once(continuation_controller, monkeypatch):
    from app.plugins import controllers

    identity, _ = continuation_controller
    checkpoint = {"create": "inventory-record"}
    continuation = "d" * 64
    seen = []

    async def worker(_, params, *, before_write=None):
        if before_write:
            before_write()
        seen.append((params["state"], params["continuation"], params["approval"]))
        if not params["state"]:
            return Outcome(status="progress", message="Prepared", state=checkpoint, continuation=continuation)
        if params["action"] == "preview":
            return Outcome(status="progress", message="Inspecting", state=checkpoint)
        if params["continuation"]:
            raise asyncio.CancelledError  # A host interruption after dispatch.
        return Outcome(status="review", message="Discover the previous write", state=checkpoint)

    monkeypatch.setattr(controllers, "dispatch", worker)
    async def run(action="sync"):
        await controllers.run(identity, action=action, force=True)

    await run()
    monkeypatch.setattr(controllers, "BOOT", "restarted-before-dispatch")
    await run("preview")
    with pytest.raises(asyncio.CancelledError):
        await run()
    monkeypatch.setattr(controllers, "BOOT", "restarted-after-dispatch")
    await run()
    assert seen == [({}, "", ""), (checkpoint, "", ""),
                    (checkpoint, continuation, ""), (checkpoint, "", "")]


@pytest.mark.parametrize("change", ["configuration", "registry"])
async def test_continuation_is_private_and_bound_to_saved_intent(continuation_controller, monkeypatch, change):
    from app.plugins import controllers
    from conftest import create_server

    identity, client = continuation_controller
    continuation = "c" * 64
    seen = []

    async def worker(_, params):
        seen.append(params["continuation"])
        if not params["state"]:
            return Outcome(status="progress", message="Prepared", state={"planned": True}, continuation=continuation)
        return Outcome(status="review", message="Check previous operation", state=params["state"])

    monkeypatch.setattr(controllers, "dispatch", worker)
    await controllers.run(identity, force=True)
    control = "/api/settings/plugins/org.example/inventory/controller"
    saved = client.get(control).raise_for_status().json()
    assert continuation not in json.dumps(saved)
    if change == "registry":
        create_server(client, name="changed-registry")
    else:
        client.put(control, json={"hostname": saved["hostname"], "revision": saved["revision"],
                                  "targets": {}, "config": {}}).raise_for_status()
    await controllers.run(identity, force=True)
    assert seen == ["", ""]


def test_privileged_identity_is_bound_to_route_approval_and_active_user(monkeypatch):
    import time
    from types import SimpleNamespace

    from app.plugins import endpoint_identity
    from app.runners.builtin import INTERNAL_HEADER, INTERNAL_SECRET
    from starlette.requests import Request

    route = {"target":"server-id","path":"/secure/s/builtin/mcp","canonical":"/s/builtin/mcp","generation":"1",
             "assertion":{"userClaim":"name","identities":{"name":["alice"]}}}
    identity = "org.example/ingress"
    row = {"revision":"r1","digest":"package1","verified":time.time(),"boot":endpoint_identity.controllers.BOOT,
           "routes":{route["path"]:route}}
    claims = {"exp":time.time()+120,"name":"alice"}
    proof = endpoint_identity.issue(identity, row, route, claims)
    assert proof and not endpoint_identity.issue(identity,row,route,{**claims,"name":"anyone"})
    def req(internal, value):
        headers = [(endpoint_identity.HEADER.encode(), value.encode())]
        if internal:
            headers.append((INTERNAL_HEADER.encode(),INTERNAL_SECRET.encode()))
        return Request({"type":"http","headers":headers})
    monkeypatch.setattr(endpoint_identity, "enforcement_enabled", lambda s:True)
    monkeypatch.setattr(endpoint_identity.controllers, "read", lambda s,p:row)
    monkeypatch.setattr(endpoint_identity.controllers, "lease_valid", lambda s,p,r:True)
    monkeypatch.setattr(endpoint_identity.controllers,"registry_view", lambda s:{route["target"]:{"generation":"1","path":route["canonical"]}})
    user = SimpleNamespace(control_mcp=True, role="member")
    monkeypatch.setattr(endpoint_identity.repo,"match_user_by_name", lambda s,n:user if n=="alice" else None)
    assert endpoint_identity.user(req(False,proof),None) is None
    assert endpoint_identity.user(req(True,proof),None) is user
    with monkeypatch.context() as other:
        other.setattr(endpoint_identity, "_KEY", b"independent-test-issuer-key-32-bytes")
        other_proof = endpoint_identity.issue(identity, row, route, claims)
    assert endpoint_identity.user(req(True,other_proof),None) is None
    old_revision = endpoint_identity.issue(identity, {**row, "revision":"old"}, route, claims)
    assert endpoint_identity.user(req(True,old_revision),None) is None
    user.control_mcp = False
    assert endpoint_identity.user(req(True,proof),None) is None
    user.control_mcp = True
    row["routes"] = {}
    assert endpoint_identity.user(req(True,proof),None) is None

    route = {**route, "target": "group:all:1", "canonical": "/g/all/mcp", "path": "/secure/g/all/mcp"}
    row["routes"] = {route["path"]: route}
    group_proof = endpoint_identity.issue(identity, row, route, claims)
    assert endpoint_identity.user(req(True,group_proof),None) is None
    user.role = "admin"
    assert endpoint_identity.user(req(True,group_proof),None) is user


@pytest.mark.parametrize("suffix", ["", "/outputs/machine"])
async def test_debug_never_collects_controller_secrets(suffix, caplog):
    from app import debug

    secret = b"opaque-value-without-any-recognizable-token-format"
    async def receive():
        return {"type":"http.request", "body":b'{"credentials":{"arbitrary":"'+secret+b'"}}'}
    async def app(scope, receive, send):
        assert secret in (await receive())["body"]
        await send({"type":"http.response.start", "status":200, "headers":[]})
        await send({"type":"http.response.body", "body":b'{"value":"'+secret+b'"}'})
    sent = []
    async def send(message):
        sent.append(message)
    scope = {"type":"http", "method":"POST", "path":"/api/settings/plugins/org.example/demo/controller"+suffix,
             "query_string":b"", "headers":[]}
    before = list(debug.TRACES)
    with caplog.at_level("DEBUG", logger="app.debug"):
        await debug.TraceMiddleware(app)(scope,receive,send)
    assert secret in sent[-1]["body"]
    assert list(debug.TRACES) == before
    assert secret.decode() not in caplog.text


def test_oauth_binding_requires_fixed_endpoints_a_secret_slot_and_explicit_grants():
    profile = {"version": 1, "binding": "token", "label": "Connect inventory",
               "issuer": "https://identity.example", "authorize": "https://identity.example/consent",
               "token": "https://identity.example/token", "scopes": ["inventory.read", "api://example/access_as_user"]}
    form = {**FORM, "fields": [{"key": "token", "kind": "secret", "label": "Token"}], "oauth": profile}
    data = {**PACKAGE, "worker": {"runtime": "python", "source": "pass"},
            "requests": [*GRANTS, "credentials.bind", "credentials.oauth"], "contributes": [form]}
    assert Package.model_validate(data).contributes[0].oauth.binding == "token"
    for change in ({"requests": [*GRANTS, "credentials.bind"]},
                   {"requests": [*GRANTS, "credentials.oauth"]},
                   {"contributes": [{**form, "fields": []}]},
                   {"contributes": [{**form, "oauth": {**profile, "token": "http://bad.example/token"}}]}):
        with pytest.raises(ValidationError):
            Package.model_validate({**data, **change})


def test_dependent_options_contract_accepts_existing_and_independent_forms():
    from app.plugins.controller_contract import Controller

    assert Controller(**FORM).fields == []
    fields = [
        {"key": "workspace", "label": "Workspace", "kind": "text"},
        {"key": "project", "label": "Project", "kind": "text", "dependsOn": "workspace"},
    ]
    assert Controller(**{**FORM, "fields": fields}).fields[1].dependsOn == "workspace"
    assert Controller(**{**FORM, "fields": fields, "hostnameOptionsFrom": "project"}).hostnameOptionsFrom == "project"
    with pytest.raises(ValidationError):
        Controller(**{**FORM, "fields": fields, "hostnameOptionsFrom": "unknown"})
    for replacement in ({"dependsOn": "missing"}, {"dependsOn": "project"}, {"kind": "secret"}):
        invalid = [fields[0], {**fields[1], **replacement}]
        with pytest.raises(ValidationError):
            Controller(**{**FORM, "fields": invalid})


async def test_draft_options_leave_saved_lease_and_choices_alone(ready_controller, monkeypatch):
    from app.plugins import controllers

    row, _ = ready_controller
    before = row.copy()

    async def discover(_, params):
        assert params["action"] == "discover" and params["config"] == {"workspace": "B"}
        return Outcome(status="discovered", message="Choose a project", choices={"project": {"2": "Beta"}})

    monkeypatch.setattr(controllers, "dispatch", discover)
    result = await controllers.run("org.example/test", action="discover", force=True, draft_config={"workspace": "B"})
    assert result["choices"]["project"] == {"2": "Beta"}
    assert row == before


async def test_draft_discovery_rejects_state_writes(ready_controller, monkeypatch):
    from app.plugins import controllers

    row, _ = ready_controller
    before = row.copy()

    async def invalid(_, params):
        return Outcome(status="discovered", message="secret error detail", state={"modified": True})

    monkeypatch.setattr(controllers, "dispatch", invalid)
    result = await controllers.run("org.example/test", action="discover", force=True, draft_config={})
    assert result["status"] == "retry" and result["choices"] == {}
    assert "secret" not in result["message"] and row == before


def test_activity_records_controller_setup_but_not_a_reverification(continuation_controller):
    identity, client = continuation_controller
    path = "/api/settings/plugins/" + identity + "/controller"
    with client:
        feed = "/api/activity?category=config"
        history = client.get(feed).json()["events"]
        # This installation contains the initial package approval and its first setup.
        assert [event["label"] for event in history] == ["Configuration saved"] * 2
        detail = client.get(path).json()
        client.put(path, json={"hostname": "inventory.example", "targets": {}, "config": {},
                               "revision": detail["revision"]}).raise_for_status()
        assert client.get(feed).json()["events"] == history
