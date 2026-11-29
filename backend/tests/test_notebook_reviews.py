"""A tools-only client proposes a change for its owner to review on the dashboard."""

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
import test_notebook_edits as notebook
from app.config import get_settings
from test_control_mcp import _call
from test_notebook_edits import (
    ADMIN,
    EDIT,
    PACKAGE,
    PLUGINS,
    apply_change,
    preview_change,
)

# Reuse the packed worker and native workspace fixtures from the guarded edit contract.
gateway = notebook.gateway
workspace = notebook.workspace


@pytest.fixture(autouse=True)
def enable_control_mcp(monkeypatch):
    monkeypatch.setattr(get_settings(), "control_mcp", True)


def tools_preview(gateway, route):
    namespace, name = PACKAGE.split("/")
    error, plan = _call(
        gateway,
        "preview_notebook_edit",
        {
            "namespace": namespace,
            "name": name,
            "server_id": route.split("/")[-2],
            **EDIT,
        },
    )
    assert not error, plan
    return plan


def test_tools_only_preview_returns_review_link(gateway, workspace):
    route, _ = workspace
    plan = tools_preview(gateway, route)
    assert plan["review_url"] == f"/?review={plan['operation_id']}"


def test_reopen_after_restart_with_second_owner_credential(gateway, workspace):
    route, editor = workspace
    plan = tools_preview(gateway, route)
    owner = gateway.get("/api/auth/status").json()["user"]["id"]
    token = gateway.post(f"/api/users/{owner}/credentials", headers=ADMIN).json()[
        "token"
    ]
    # An independent gateway process opens the same installation with a fresh client.
    restart = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from app.main import app
from fastapi.testclient import TestClient
with TestClient(app, headers={"host": "127.0.0.1", "Authorization": "Bearer " + sys.stdin.read()}) as client:
    reply = client.get(sys.argv[1])
    reply.raise_for_status()
    print(reply.text)
    decision = client.post(sys.argv[2])
    decision.raise_for_status()
    print(decision.json()["status"])
""",
            f"/api/blueprints/changes/{plan['operation_id']}",
            f"{route}/{plan['operation_id']}/apply",
        ],
        check=False,
        input=token,
        env={**os.environ, "MCPE_DATA_DIR": str(get_settings().data_dir)},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert restart.returncode == 0, restart.stderr
    review = json.loads(restart.stdout.splitlines()[-2])
    assert restart.stdout.splitlines()[-1] == "applied"
    assert editor.execute("SELECT source FROM cells ORDER BY document").fetchall() == [
        ("mean(samples)",),
        ("human work",),
    ]
    assert (
        review["status"],
        review["target"],
        review["expected_revision"],
        review["before"],
        review["replacement"],
    ) == (
        "pending",
        {"document": "north", "execution_target": "kernel-1", "cell": "summary"},
        "rev-7",
        "sum(samples)",
        "mean(samples)",
    )


def test_reopen_leaves_original_deadline_and_expired_edit_untouched(
    gateway, workspace, monkeypatch
):
    route, editor = workspace
    monkeypatch.setattr(time, "time", lambda: 1_800_000_000)
    plan = preview_change(gateway, route)
    url = f"/api/blueprints/changes/{plan['operation_id']}"
    monkeypatch.setattr(time, "time", lambda: 1_800_086_399)
    assert gateway.get(url).json()["expires_at"] == 1_800_086_400
    monkeypatch.setattr(time, "time", lambda: 1_800_086_400)
    assert gateway.get(url).json() == {"status": "expired"}
    assert apply_change(gateway, route, plan).json() == {"status": "expired"}
    assert editor.execute(
        "SELECT source FROM cells WHERE document='north'"
    ).fetchone() == ("sum(samples)",)


def test_declined_operation_stays_declined_on_approval(gateway, workspace):
    route, editor = workspace
    plan = preview_change(gateway, route)
    url = f"/api/blueprints/changes/{plan['operation_id']}"
    assert gateway.post(url + "/decline").json() == {"status": "declined"}
    assert apply_change(gateway, route, plan).json() == {"status": "declined"}
    assert gateway.get(url).json()["status"] == "declined"
    assert editor.execute(
        "SELECT revision FROM cells WHERE document='north'"
    ).fetchone() == ("rev-7",)


def test_tools_only_status_is_read_only(gateway, workspace):
    route, editor = workspace
    plan = preview_change(gateway, route)
    error, result = _call(
        gateway, "notebook_edit_status", {"operation_id": plan["operation_id"]}
    )
    assert not error, result
    assert result["status"] == "pending"
    assert editor.execute(
        "SELECT revision FROM cells WHERE document='north'"
    ).fetchone() == ("rev-7",)


@pytest.mark.parametrize(
    "gateway",
    [
        lambda directory: (
            f"""
from pathlib import Path
from time import sleep
hold = Path({str(directory / "hold")!r})
if hold.exists():
    hold.with_suffix('.started').touch()
    while hold.exists():
        sleep(.01)
"""
        )
    ],
    indirect=True,
)
def test_revocation_while_approval_worker_starts_preserves_cell(
    gateway, workspace, tmp_path
):
    route, editor = workspace
    plan = preview_change(gateway, route)
    hold = tmp_path / "hold"
    hold.touch()
    with ThreadPoolExecutor(1) as pool:
        approving = pool.submit(apply_change, gateway, route, plan)
        try:
            deadline = time.monotonic() + 4
            while not hold.with_suffix(".started").exists():
                assert time.monotonic() < deadline
                time.sleep(0.01)
            gateway.delete(
                f"{PLUGINS}/{PACKAGE}/approval", headers=ADMIN
            ).raise_for_status()
        finally:
            hold.unlink()
        assert approving.result().status_code == 404
    assert editor.execute(
        "SELECT revision FROM cells WHERE document='north'"
    ).fetchone() == ("rev-7",)


def test_review_rechecks_access_without_caching_owner_content(gateway, workspace):
    route, _ = workspace
    plan = preview_change(gateway, route)
    url = f"/api/blueprints/changes/{plan['operation_id']}"
    assert gateway.get(url, headers=ADMIN).status_code == 404
    assert gateway.post(url + "/decline", headers=ADMIN).status_code == 404
    assert gateway.get(url).headers.get("cache-control") == "no-store"


def test_ownership_transfer_back_cannot_reopen_old_review(gateway, workspace):
    route, _ = workspace
    plan = preview_change(gateway, route)
    owner = gateway.get("/api/auth/status").json()["user"]["id"]
    server = "/api/servers/" + route.split("/")[-2]
    for new_owner in (None, owner):
        gateway.patch(
            server, headers=ADMIN, json={"owner_id": new_owner}
        ).raise_for_status()
    url = f"/api/blueprints/changes/{plan['operation_id']}"
    assert gateway.get(url).status_code == 404
    assert gateway.post(url + "/decline").status_code == 404
    assert apply_change(gateway, route, plan).status_code == 404


def test_competing_approvals_record_one_native_edit(gateway, workspace):
    route, editor = workspace
    editor.executescript("""
        CREATE TABLE native_history (source TEXT);
        CREATE TRIGGER record_edit AFTER UPDATE OF source ON cells BEGIN
            INSERT INTO native_history VALUES (NEW.source);
        END;
    """)
    plan = tools_preview(gateway, route)
    with ThreadPoolExecutor(2) as pool:
        approvals = [pool.submit(apply_change, gateway, route, plan) for _ in range(2)]
        for approval in approvals:
            approval.result().raise_for_status()
    error, result = _call(
        gateway, "notebook_edit_status", {"operation_id": plan["operation_id"]}
    )
    assert not error and result["status"] == "applied"
    assert editor.execute("SELECT source FROM native_history").fetchall() == [
        ("mean(samples)",)
    ]
