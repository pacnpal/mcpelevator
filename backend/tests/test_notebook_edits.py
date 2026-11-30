"""Drive a packed Notebook Studio worker through its gated operator API."""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from app.config import get_settings
from app.main import app
from app.registry import service
from conftest import LOOPBACK
from fastapi.testclient import TestClient

SDK = Path(__file__).parents[1] / "sdk"
EXAMPLE = SDK / "examples/notebook-studio"
PACKAGE = "org.mcpelevator/notebook-studio"
PLUGINS = "/api/settings/plugins"
ADMIN = {"Authorization": "Bearer notebook-test-admin"}


@pytest.fixture
def gateway(tmp_path, monkeypatch, request):
    monkeypatch.setattr("app.db._engine", None)
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    monkeypatch.setattr(get_settings(), "admin_token", "notebook-test-admin")
    package = tmp_path / "plugins" / (PACKAGE + ".json")
    package.parent.mkdir(parents=True)
    author = EXAMPLE / "plugin.py"
    extra = getattr(request, "param", None)
    if callable(extra):
        extra = extra(tmp_path)
    if isinstance(extra, tuple):
        author = tmp_path / "peer.mts"
        author.write_text(extra[1])
    elif extra:
        author = tmp_path / "peer.py"
        author.write_text((EXAMPLE / "plugin.py").read_text() + extra)
    cli = [sys.executable, "-c", "from mcpe_recipe.cli import main; main()"]
    if external := os.getenv("MCPE_TEST_RECIPE_CLI"):
        cli = [external]
    if author.suffix == ".mts":
        cli = (
            [external]
            if (external := os.getenv("MCPE_TEST_RECIPE_NPM_CLI"))
            else ["node", SDK / "cli.mjs"]
        )
    with package.open("wb") as out:
        subprocess.run(
            [*cli, "pack-blueprint", EXAMPLE / "manifest.json", author],
            cwd=SDK,
            check=True,
            stdout=out,
        )
    # Each test has its own installation, including the persisted config-hash salt.
    service._config_hash_salt.cache_clear()
    try:
        with TestClient(app, headers=LOOPBACK) as client:
            yield client
    finally:
        service._config_hash_salt.cache_clear()


def test_operator_reviews_notebook_change_grant(gateway):
    inventory = gateway.get(PLUGINS).json()
    assert [(p["name"], p["grants"]) for p in inventory] == [
        ("notebook-studio", ["workspace.change"])
    ]


EDIT = {
    "document": "north",
    "execution_target": "kernel-1",
    "cell": "summary",
    "replacement": "mean(samples)",
}


@pytest.fixture
def workspace(gateway, tmp_path):
    [package] = gateway.get(PLUGINS).json()
    gateway.put(
        f"{PLUGINS}/{PACKAGE}/approval",
        json={"digest": package["digest"], "grants": package["grants"]},
    ).raise_for_status()
    gateway.patch(
        "/api/settings", headers=ADMIN, json={"control_plane_auth": "always"}
    ).raise_for_status()
    user = gateway.post(
        "/api/users", headers=ADMIN, json={"name": "Notebook owner", "role": "member"}
    ).json()
    token = gateway.post(f"/api/users/{user['id']}/credentials", headers=ADMIN).json()[
        "token"
    ]
    gateway.headers["Authorization"] = f"Bearer {token}"
    server = gateway.post(
        "/api/servers",
        json={"runner": "remote", "name": "Lab", "command": "http://127.0.0.1:9/mcp"},
    ).json()
    path = tmp_path / "workspaces" / PACKAGE / server["id"] / "0" / "notebook.sqlite"
    path.parent.mkdir(parents=True)
    editor = sqlite3.connect(path)
    editor.executescript((EXAMPLE / "workspace.sql").read_text())
    try:
        yield f"/api/blueprints/{PACKAGE}/servers/{server['id']}/changes", editor
    finally:
        editor.close()


def preview_change(gateway, route, **edit):
    response = gateway.post(route + "/preview", json={**EDIT, **edit})
    assert response.status_code == 200, response.text
    return response.json()


def test_preview_shows_bound_cell_and_kernel_without_editing(gateway, workspace):
    route, editor = workspace
    result = preview_change(gateway, route)
    assert result["target"] == {
        "document": "north",
        "execution_target": "kernel-1",
        "cell": "summary",
    }
    assert (result["before"], result["replacement"], result["expected_revision"]) == (
        "sum(samples)",
        "mean(samples)",
        "rev-7",
    )
    assert editor.execute(
        "SELECT source FROM cells WHERE document='north'"
    ).fetchone() == ("sum(samples)",)


def apply_change(gateway, route, plan, **kwargs):
    return gateway.post(f"{route}/{plan['operation_id']}/apply", **kwargs)


def test_focus_switch_keeps_edit_on_reviewed_document(gateway, workspace):
    route, editor = workspace
    plan = preview_change(gateway, route)
    with editor:
        editor.execute("UPDATE desktop SET focused='south'")
    result = apply_change(gateway, route, plan)
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "applied"
    assert editor.execute("SELECT source FROM cells ORDER BY document").fetchall() == [
        ("mean(samples)",),
        ("human work",),
    ]


def test_concurrent_native_edit_preserves_newer_revision(gateway, workspace):
    route, editor = workspace
    plan = preview_change(gateway, route)
    editor.execute(
        "UPDATE cells SET source='new finding', revision='rev-8' WHERE document='north'"
    )
    editor.commit()
    result = apply_change(gateway, route, plan).json()
    assert result == {"status": "conflict"}
    assert preview_change(gateway, route)["before"] == "new finding"


def test_closing_document_refuses_reviewed_edit(gateway, workspace):
    route, editor = workspace
    plan = preview_change(gateway, route)
    with editor:
        editor.execute("UPDATE documents SET opened=0 WHERE id='north'")
    assert apply_change(gateway, route, plan).json() == {"status": "conflict"}
    assert editor.execute(
        "SELECT source FROM cells WHERE document='north'"
    ).fetchone() == ("sum(samples)",)


@pytest.mark.parametrize(
    "disconnect",
    [
        "UPDATE kernels SET connected=0",
        "UPDATE documents SET kernel='kernel-2' WHERE id='north'",
    ],
)
def test_lost_or_replaced_kernel_preserves_cell(gateway, workspace, disconnect):
    route, editor = workspace
    plan = preview_change(gateway, route)
    with editor:
        editor.execute(disconnect)
    assert apply_change(gateway, route, plan).json() == {"status": "conflict"}
    assert editor.execute(
        "SELECT revision FROM cells WHERE document='north'"
    ).fetchone() == ("rev-7",)


def test_provider_without_atomic_preconditions_offers_only_a_draft(gateway, workspace):
    route, editor = workspace
    with editor:
        editor.execute("UPDATE documents SET atomic_edits=0")
    plan = preview_change(gateway, route)
    assert plan["status"] == "draft"
    assert "operation_id" not in plan
    assert (plan["before"], plan["replacement"]) == ("sum(samples)", "mean(samples)")


def test_lost_atomic_capability_refuses_apply(gateway, workspace):
    route, editor = workspace
    plan = preview_change(gateway, route)
    with editor:
        editor.execute("UPDATE documents SET atomic_edits=0")
    assert apply_change(gateway, route, plan).json() == {"status": "conflict"}
    assert editor.execute(
        "SELECT revision FROM cells WHERE document='north'"
    ).fetchone() == ("rev-7",)


def test_acknowledged_retry_returns_original_native_revision(gateway, workspace):
    route, editor = workspace
    plan = preview_change(gateway, route)
    first = apply_change(gateway, route, plan).json()
    assert first == {
        "status": "applied",
        "revision": editor.execute(
            "SELECT revision FROM cells WHERE document='north'"
        ).fetchone()[0],
    }
    with editor:
        editor.execute(
            "UPDATE cells SET source='new work', revision='rev-9' WHERE document='north'"
        )
    assert apply_change(gateway, route, plan).json() == first
    assert preview_change(gateway, route)["before"] == "new work"


LOST_REPLY = """
write_cell = apply_change
def apply_change(**params):
    import os, sqlite3
    from pathlib import Path
    with sqlite3.connect(Path(params["workspace"]) / "notebook.sqlite") as db:
        db.execute("INSERT INTO deliveries VALUES (1)")
    write_cell(**params)
    os._exit(1)
"""


@pytest.mark.parametrize("gateway", [LOST_REPLY], indirect=True, ids=["lost-reply"])
def test_committed_edit_with_lost_reply_requires_reconciliation(gateway, workspace):
    route, editor = workspace
    editor.execute("CREATE TABLE deliveries (attempt INT)")
    plan = preview_change(gateway, route)
    assert apply_change(gateway, route, plan).json() == {
        "status": "reconciliation_required"
    }
    (revision,) = editor.execute(
        "SELECT revision FROM cells WHERE document='north'"
    ).fetchone()
    with editor:
        editor.execute(
            "UPDATE cells SET revision='rev-9', source='later work' WHERE document='north'"
        )
    # A fresh gateway process has no worker or request-local memory from the first call.
    retry = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from app.main import app
from fastapi.testclient import TestClient
with TestClient(app, headers={"host": "127.0.0.1", "Authorization": sys.stdin.read()}) as client:
    result = client.post(sys.argv[1])
    print(result.status_code, result.json().get("status", result.json().get("detail")))
""",
            f"{route}/{plan['operation_id']}/apply",
        ],
        cwd=SDK.parent,
        env={
            **os.environ,
            "MCPE_DATA_DIR": str(get_settings().data_dir),
            "MCPE_ADMIN_TOKEN": get_settings().admin_token,
        },
        input=gateway.headers["Authorization"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert retry.returncode == 0, retry.stderr
    assert retry.stdout.splitlines()[-1] == "200 applied"
    assert apply_change(gateway, route, plan).json() == {
        "status": "applied",
        "revision": revision,
    }
    assert editor.execute("SELECT count(*) FROM deliveries").fetchone() == (1,)
    assert preview_change(gateway, route)["before"] == "later work"


@pytest.mark.parametrize(
    "gateway",
    [
        """
edit = apply_change
def apply_change(**params):
    outcome = edit(**params)
    if outcome["status"] == "applied":
        return {"status": "applied", "undo_receipt": "provider-undo-42"}
    return outcome
"""
    ],
    indirect=True,
    ids=["undo-without-revision"],
)
def test_only_provider_supported_receipt_is_returned(gateway, workspace):
    route, _ = workspace
    plan = preview_change(gateway, route)
    assert apply_change(gateway, route, plan).json() == {
        "status": "applied",
        "undo_receipt": "provider-undo-42",
    }


@pytest.mark.parametrize(
    "gateway",
    [
        (
            "typescript",
            """
function previewChange({target}) {
  return {before: target.cell, precondition: "unsupported"};
}
""",
        )
    ],
    indirect=True,
    ids=["typescript"],
)
def test_worker_without_observable_revision_can_still_offer_a_draft(gateway, workspace):
    route, _ = workspace
    plan = preview_change(gateway, route)
    assert plan["status"] == "draft"
    assert plan["before"] == "summary"
    assert plan.get("expected_revision") is None
    assert "operation_id" not in plan


@pytest.mark.parametrize(
    "gateway",
    [
        (
            "typescript",
            """
function previewChange() {
  return {before: "old", expected_revision: "7", precondition: "atomic"};
}
function applyChange() { return {status: "conflict"}; }
""",
        )
    ],
    indirect=True,
    ids=["typescript"],
)
def test_typescript_provider_can_refuse_the_guarded_write(gateway, workspace):
    route, _ = workspace
    plan = preview_change(gateway, route)
    assert apply_change(gateway, route, plan).json() == {"status": "conflict"}


def test_another_principal_with_server_access_cannot_apply_the_review(
    gateway, workspace
):
    route, _ = workspace
    plan = preview_change(gateway, route)
    assert apply_change(gateway, route, plan, headers=ADMIN).status_code == 404
    assert apply_change(gateway, route, plan).json()["status"] == "applied"


@pytest.mark.parametrize(
    "gateway",
    [
        """
inspect_cell = preview_change
def preview_change(workspace, target):
    from pathlib import Path
    from time import sleep
    snapshot = inspect_cell(workspace, target)
    Path(workspace, "inspected").touch()
    while not Path(workspace, "resume").exists():
        sleep(0.01)
    return snapshot
"""
    ],
    indirect=True,
    ids=["delayed-reply"],
)
def test_revocation_during_preview_withholds_native_content(gateway, workspace):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    route, editor = workspace
    directory = Path(editor.execute("PRAGMA database_list").fetchone()[2]).parent
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(gateway.post, route + "/preview", json=EDIT)
        try:
            end = monotonic() + 5
            while not (directory / "inspected").exists():
                assert monotonic() < end
                sleep(0.01)
            gateway.delete(
                f"{PLUGINS}/{PACKAGE}/approval", headers=ADMIN
            ).raise_for_status()
        finally:
            (directory / "resume").touch()
        response = pending.result(timeout=5)
    assert response.status_code == 404
    assert "sum(samples)" not in response.text


def test_preview_identifies_an_unavailable_binding(gateway, workspace):
    route, _ = workspace
    reply = preview_change(gateway, route, execution_target="other-kernel")
    assert reply["status"] == "unavailable"
    assert reply["target"]["execution_target"] == "other-kernel"
    assert "operation_id" not in reply


def test_simultaneous_retries_preserve_one_native_receipt(gateway, workspace):
    from concurrent.futures import ThreadPoolExecutor

    route, editor = workspace
    plan = preview_change(gateway, route)
    with ThreadPoolExecutor(2) as pool:
        replies = list(
            pool.map(lambda _: apply_change(gateway, route, plan).json(), range(2))
        )
    (revision,) = editor.execute(
        "SELECT revision FROM cells WHERE document='north'"
    ).fetchone()
    saved = {"status": "applied", "revision": revision}
    assert saved in replies
    assert all(
        reply in (saved, {"status": "reconciliation_required"}) for reply in replies
    )
    assert apply_change(gateway, route, plan).json() == saved


@pytest.mark.parametrize(
    "gateway",
    [
        """
def apply_change(**params):
    return {"status": "conflict", "undo_receipt": "inconsistent-result"}
"""
    ],
    indirect=True,
    ids=["invalid-receipt"],
)
def test_inconsistent_acknowledgement_requires_reconciliation(gateway, workspace):
    route, _ = workspace
    plan = preview_change(gateway, route)
    for _ in range(2):
        assert apply_change(gateway, route, plan).json() == {
            "status": "reconciliation_required"
        }


@pytest.mark.parametrize(
    "gateway",
    [
        """
inspect_cell = preview_change
def preview_change(workspace, target):
    import os
    from pathlib import Path
    from time import sleep
    directory = Path(workspace)
    if (directory / "hold").exists():
        (directory / f"active-{os.getpid()}").touch()
        while (directory / "hold").exists():
            sleep(0.01)
    return inspect_cell(workspace, target)
"""
    ],
    indirect=True,
    ids=["busy-workers"],
)
def test_worker_capacity_leaves_same_notebook_edit_retryable(gateway, workspace):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    route, editor = workspace
    plan = preview_change(gateway, route)
    directory = Path(editor.execute("PRAGMA database_list").fetchone()[2]).parent
    hold = directory / "hold"
    hold.touch()
    with ThreadPoolExecutor(4) as pool:
        previews = [pool.submit(preview_change, gateway, route) for _ in range(4)]
        try:
            deadline = monotonic() + 8
            while len(list(directory.glob("active-*"))) < 4:
                assert monotonic() < deadline, "The four preview workers did not start"
                sleep(0.01)
            busy = apply_change(gateway, route, plan)
        finally:
            hold.unlink()
        for pending in previews:
            pending.result()
    assert busy.status_code == 429, busy.text
    assert apply_change(gateway, route, plan).json()["status"] == "applied"


@pytest.mark.parametrize(
    "gateway",
    [
        (
            "typescript",
            """
import {readFileSync, writeFileSync} from 'node:fs';
function previewChange() {
  return {before: "old", expected_revision: "7", precondition: "atomic"};
}
function applyChange({workspace, operation_id}) {
  writeFileSync(workspace + "/refusal", operation_id);
  process.exit(1);
}
function lookupChange({workspace, operation_id}) {
  return readFileSync(workspace + "/refusal", "utf8") === operation_id ? {status: "conflict"} : null;
}
""",
        )
    ],
    indirect=True,
    ids=["typescript"],
)
def test_typescript_worker_recovers_its_recorded_refusal(gateway, workspace):
    route, _ = workspace
    plan = preview_change(gateway, route)
    assert apply_change(gateway, route, plan).json() == {
        "status": "reconciliation_required"
    }
    assert apply_change(gateway, route, plan).json() == {"status": "conflict"}


@pytest.mark.parametrize(
    "gateway",
    [
        lambda root: (
            f"""
from pathlib import Path
if Path({str(root / "offline")!r}).exists():
    raise SystemExit()
"""
        )
    ],
    indirect=True,
    ids=["worker-offline"],
)
def test_worker_startup_failure_leaves_edit_retryable(gateway, workspace, tmp_path):
    route, _ = workspace
    plan = preview_change(gateway, route)
    offline = tmp_path / "offline"
    offline.touch()
    failure = apply_change(gateway, route, plan)
    offline.unlink()
    assert failure.status_code == 502, failure.text
    assert apply_change(gateway, route, plan).json()["status"] == "applied"


def test_review_distinguishes_native_status_and_refuses_disconnected_edit(gateway, workspace):
    route, editor = workspace
    plan = preview_change(gateway, route)
    review = f"/api/blueprints/changes/{plan['operation_id']}"
    locator = gateway.get(review).json()["native_locator"]
    assert locator.endswith("/north/summary")

    def check():
        response = gateway.post(review + "/diagnostics")
        assert response.status_code == 200, response.text
        return response.json()["native_target"]

    assert check() == {
        "application": "connected", "document": "open", "execution_target": "available",
    }
    with editor:
        editor.execute("UPDATE desktop SET connected=0, focused='south'")
    assert check() == {
        "application": "disconnected", "document": "open", "execution_target": "available",
    }
    with editor:
        editor.execute("UPDATE desktop SET connected=1")
        editor.execute("UPDATE documents SET opened=0 WHERE id='north'")
        editor.execute("UPDATE kernels SET connected=0")
    assert check() == {
        "application": "connected", "document": "closed", "execution_target": "unavailable",
    }
    database = Path(editor.execute("PRAGMA database_list").fetchone()[2])
    offline = database.with_suffix(".offline")
    database.rename(offline)
    assert check() == {
        "application": "unknown", "document": "unknown", "execution_target": "unknown",
    }
    assert gateway.get(review).json()["native_locator"] == locator
    assert gateway.get(review).json()["status"] == "pending"
    offline.rename(database)
    with editor:
        editor.execute("UPDATE desktop SET connected=0")
        editor.execute("UPDATE documents SET opened=1")
        editor.execute("UPDATE kernels SET connected=1")
    assert apply_change(gateway, route, plan).json() == {"status": "conflict"}


def test_disconnected_target_can_be_inspected_without_an_edit(gateway, workspace):
    route, editor = workspace
    with editor:
        editor.execute("UPDATE desktop SET connected=0")
    target = {name: EDIT[name] for name in ("document", "execution_target", "cell")}
    response = gateway.post(route + "/inspect", json=target)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["native_target"] == {
        "application": "disconnected", "document": "open", "execution_target": "available",
    }
    assert report["native_locator"].endswith("/north/summary")
    assert not {"operation_id", "review_url", "before", "replacement"} & report.keys()
    unavailable = preview_change(gateway, route)
    assert unavailable == {
        "status": "unavailable",
        "target": target,
        "native_locator": report["native_locator"],
        "native_target": report["native_target"],
    }
