"""Dashboard viewer through the same owner-facing API as desktop sign-in."""

import time

import pytest
import test_account_setup as setup

client = setup.client
desktop = setup.desktop
mounted_provider = setup.mounted_provider
named_operator = setup.named_operator
built = setup.built


def test_owner_can_open_an_approved_browser_attempt(client, built):
    response = client.post(built + "/viewer")
    assert response.status_code == 201, response.text
    assert response.json()["attempt"]


def test_viewer_runs_the_approved_login_in_the_serving_profile(
    client, built, tmp_path, monkeypatch
):
    install_display(tmp_path, monkeypatch)
    client.post(built + "/viewer").raise_for_status()
    for _ in range(50):
        result = client.post(built + "/verify")
        if result.json().get("state") == "verified":
            break
        time.sleep(0.02)
    assert result.json()["state"] == "verified"


def install_display(tmp_path, monkeypatch):
    """Stand in for Xvfb on a workstation without the image's X server."""
    import os

    executable = tmp_path / "Xvfb"
    executable.write_text("#!/bin/sh\necho 101\nexec sleep 60\n")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")


@pytest.fixture
def held(built, monkeypatch, tmp_path):
    install_display(tmp_path, monkeypatch)
    marker = tmp_path / "login-open"
    monkeypatch.setenv("FIXTURE_LOGIN_MARKER", str(marker))
    yield built + "/viewer"
    marker.unlink(missing_ok=True)


def test_owner_reconnects_without_starting_another_browser(client, held):
    attempt = client.post(held).json()["attempt"]
    response = client.get(held)
    assert response.json().get("attempt") == attempt, response.text


def test_viewer_holds_the_same_profile_as_desktop_actions(client, held, built):
    client.post(held).raise_for_status()
    assert client.post(built + "/verify").status_code == 409


def test_cancel_stops_login_and_retires_only_that_attempt(client, held, built):
    first = client.post(held).json()["attempt"]
    stopped = client.delete(f"{held}/{first}")
    assert stopped.status_code == 204, stopped.text
    second = client.post(held).json()["attempt"]
    assert first != second
    assert client.delete(f"{held}/{first}").status_code == 404
    assert client.get(held).json()["attempt"] == second
    client.delete(f"{held}/{second}").raise_for_status()
    assert client.post(built + "/verify").json()["state"] == "sign-in-required"


def test_expired_attempt_releases_the_profile_without_relaunch(
    client, held, built, monkeypatch
):
    from app.account_setup import viewer

    monkeypatch.setattr(viewer, "ATTEMPT_SECONDS", 0.15, raising=False)
    client.post(held).raise_for_status()
    time.sleep(0.35)
    assert client.get(held).json()["state"] == "expired"
    assert client.post(built + "/verify").json()["state"] == "sign-in-required"


def test_gateway_restart_discards_the_viewer(client, held):
    from app.main import create_app
    from fastapi.testclient import TestClient

    with TestClient(create_app(), headers=client.headers) as first:
        first.post(held).raise_for_status()
    with TestClient(create_app(), headers=client.headers) as restarted:
        assert restarted.get(held).json() == {"state": "idle"}


def test_attempt_delivers_only_its_current_display_frame(client, held, tmp_path):
    import base64

    capture = tmp_path / "import"
    capture.write_text("#!/bin/sh\nprintf 'synthetic display frame'\n")
    capture.chmod(0o755)
    attempt = client.post(held).json()["attempt"]
    wait_until_open(client, held)
    frame = client.get(f"{held}/{attempt}/frame")
    assert frame.status_code == 200, frame.text
    assert base64.b64decode(frame.json()["jpeg"]) == b"synthetic display frame"
    assert frame.headers["cache-control"] == "no-store"
    assert client.get(f"{held}/other/frame").status_code == 404


def wait_until_open(client, held):
    deadline = time.monotonic() + 3
    while client.get(held).json().get("state") != "open":
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_owner_can_type_and_click_inside_the_private_viewer(client, held, tmp_path):
    tool = tmp_path / "xdotool"
    tool.write_text("#!/bin/sh\ncat >/dev/null\n")
    tool.chmod(0o755)
    attempt = client.post(held).json()["attempt"]
    wait_until_open(client, held)
    path = f"{held}/{attempt}/input"
    for event in [{"click": [30, 40]}, {"key": "a"}, {"key": "Enter"}]:
        assert client.post(path, json=event).status_code == 204
    for event in [
        {"clipboard": "x"},
        {"file": "x"},
        {"record": True},
        {"key": "ctrl+v"},
    ]:
        assert client.post(path, json=event).status_code == 422


def test_revoking_provider_ends_unattended_login(client, held, built):

    path = "/api/settings/plugins/desktop/lists/approval"
    pin = next(
        p
        for p in client.get("/api/settings/plugins").json()
        if p["namespace"] == "desktop"
    )
    client.post(held).raise_for_status()
    wait_until_open(client, held)
    client.delete(path).raise_for_status()
    time.sleep(1.25)
    client.put(path, json={k: pin[k] for k in ("digest", "grants")}).raise_for_status()
    assert client.post(built + "/verify").json().get("state") == "sign-in-required"


def test_setup_offers_dashboard_sign_in_where_the_viewer_is_installed(
    client, desktop, tmp_path, monkeypatch
):
    install_display(tmp_path, monkeypatch)
    for name in ("import", "xdotool", "chromium"):
        (tmp_path / name).symlink_to(tmp_path / "Xvfb")
    assert client.get(desktop).json().get("dashboard_viewer") is True


def test_two_owners_cannot_reconnect_to_each_others_viewers(client, built, held):
    from test_ownership import _bearer, _reset, _setup

    server = built.removesuffix("/account-setup")
    try:
        admin, first, uid = _setup(client, local_runners=True)
        config = client.get(server, headers=admin).json()
        client.patch(server, headers=admin, json={"owner_id": uid}).raise_for_status()
        second_user = client.post(
            "/api/users",
            headers=admin,
            json={
                "name": "Second viewer",
                "role": "member",
                "local_runners": True,
            },
        ).json()["id"]
        second = _bearer(
            client.post(f"/api/users/{second_user}/credentials", headers=admin).json()[
                "token"
            ]
        )
        new = client.post(
            "/api/servers",
            headers=second,
            json={
                **{
                    k: config[k]
                    for k in (
                        "runner",
                        "command",
                        "args",
                        "repo_url",
                        "repo_ref",
                        "post_clone_script",
                    )
                },
                "name": "Other lists",
            },
        )
        new.raise_for_status()
        other = f"/api/servers/{new.json()['id']}/account-setup"
        for path, owner in ((built, first), (other, second)):
            client.post(path + "/build", headers=owner).raise_for_status()
        one = client.post(held, headers=first).json()["attempt"]
        two = client.post(other + "/viewer", headers=second).json()["attempt"]
        assert one != two
        assert client.get(held, headers=second).status_code == 404
        assert client.get(f"{held}/{two}/frame", headers=first).status_code == 404
        assert client.get(held, headers=admin).status_code == 403
        assert client.get(other + "/viewer", headers=second).json()["attempt"] == two
        client.delete(f"{held}/{one}", headers=first).raise_for_status()
        client.delete(f"{other}/viewer/{two}", headers=second).raise_for_status()
    finally:
        _reset()


def test_completed_sign_in_receipt_is_short_lived(client, built, tmp_path, monkeypatch):
    from app.account_setup import viewer

    install_display(tmp_path, monkeypatch)
    monkeypatch.setattr(viewer, "RECEIPT_SECONDS", 0.1, raising=False)
    endpoint = built + "/viewer"
    attempt = client.post(endpoint).json()["attempt"]
    deadline = time.monotonic() + 3
    while (
        time.monotonic() < deadline and client.get(endpoint).json()["state"] != "idle"
    ):
        time.sleep(0.05)
    assert client.get(f"{endpoint}/{attempt}/frame").status_code == 404


def test_cancel_lets_the_display_remove_its_socket(client, held, tmp_path):
    import sys

    socket_file = tmp_path / "display-socket"
    executable = tmp_path / "Xvfb"
    executable.write_text(
        f"#!{sys.executable}\nimport pathlib, signal, sys\n"
        f"path = pathlib.Path({str(socket_file)!r})\n"
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit())\n"
        "path.touch()\ntry:\n print(101, flush=True)\n signal.pause()\nfinally:\n path.unlink()\n"
    )
    attempt = client.post(held).json()["attempt"]
    wait_until_open(client, held)
    client.delete(f"{held}/{attempt}").raise_for_status()
    assert not socket_file.exists()


def test_setup_identifies_an_attached_serving_desktop(client, desktop, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":99")
    assert client.get(desktop).json().get("desktop_display") is True


def test_operator_server_restart_closes_the_current_attempt(client, held, built):
    server = built.removesuffix("/account-setup")
    client.post(server + "/enable").raise_for_status()
    try:
        client.post(held).raise_for_status()
        wait_until_open(client, held)
        client.post(server + "/restart").raise_for_status()
        assert client.get(held).json() == {"state": "idle"}
    finally:
        client.post(server + "/disable").raise_for_status()


def test_restart_during_checkout_check_cannot_launch_a_stale_viewer(
    client, held, built, tmp_path
):
    import shutil
    import sys
    from concurrent.futures import ThreadPoolExecutor

    server = built.removesuffix("/account-setup")
    client.post(server + "/enable").raise_for_status()
    marker = tmp_path / "held-check"
    git = tmp_path / "git"
    executable = shutil.which("git")
    git.write_text(
        f"#!{sys.executable}\nimport os, pathlib, sys, time\n"
        f"path = pathlib.Path({str(marker)!r})\n"
        "if sys.argv[1:] == ['rev-parse', 'HEAD']:\n path.touch()\n"
        " while path.exists(): time.sleep(.01)\n"
        f"os.execv({executable!r}, ['git', *sys.argv[1:]])\n"
    )
    git.chmod(0o755)
    try:
        with ThreadPoolExecutor() as pool:
            opening = pool.submit(client.post, held)
            try:
                deadline = time.monotonic() + 5
                while not marker.exists():
                    assert time.monotonic() < deadline
                    time.sleep(0.02)
                client.post(server + "/restart").raise_for_status()
            finally:
                marker.unlink(missing_ok=True)
            assert opening.result().status_code == 409
        assert client.get(held).json() == {"state": "idle"}
    finally:
        client.post(server + "/disable").raise_for_status()


def test_viewer_stays_on_private_x_display_on_a_wayland_host(
    client, built, tmp_path, monkeypatch
):
    install_display(tmp_path, monkeypatch)
    check = tmp_path / "display.cjs"
    check.write_text(
        "if (process.argv.includes('login-browser') && "
        "(process.env.WAYLAND_DISPLAY || process.env.XDG_SESSION_TYPE !== 'x11')) "
        "process.exit(1);"
    )
    monkeypatch.setenv("NODE_OPTIONS", f"--require={check}")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-fixture")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    path = built + "/viewer"
    client.post(path).raise_for_status()
    deadline = time.monotonic() + 5
    while (state := client.get(path).json()["state"]) in {"opening", "open"}:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert state == "signed-in"


def test_viewer_smoke_bootstraps_named_server_owner(client):
    from account_setup_fixtures.viewer_smoke import bootstrap_owner
    from test_ownership import _reset

    client.base_url = client.base_url.join("api/")
    try:
        dashboard_token = bootstrap_owner(client)
        server = (
            client.post(
                "/servers",
                headers={"Authorization": f"Bearer {dashboard_token}"},
                json={
                    "name": "Synthetic browser",
                    "runner": "command",
                    "command": "echo",
                },
            )
            .raise_for_status()
            .json()
        )
        assert server["owner_id"] is not None
        status = client.get(
            "/auth/status", headers={"Authorization": f"Bearer {dashboard_token}"}
        ).raise_for_status().json()
        assert status["authenticated"] and status["enforced"]
        assert status["user"]["id"] == server["owner_id"]
        assert status["user"]["role"] == "member"
        assert client.get("/servers", headers={"Authorization": ""}).status_code == 401
    finally:
        _reset()


def test_transfer_retires_open_viewer_before_logout_completes(
    client, held, built, tmp_path, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor

    from test_ownership import _setup
    from test_personal_accounts import wait_for_file

    admin, member, uid = _setup(client, local_runners=True)
    attempt = client.post(held).raise_for_status().json()["attempt"]
    wait_until_open(client, held)
    logout = tmp_path / "logout-active"
    monkeypatch.setenv("FIXTURE_LOGOUT_MARKER", str(logout))
    server = built.removesuffix("/account-setup")
    with ThreadPoolExecutor() as pool:
        transfer = pool.submit(
            client.patch, server, headers=admin, json={"owner_id": uid}
        )
        try:
            wait_for_file(logout)
            assert client.get(f"{held}/{attempt}/frame").status_code == 404
            assert client.post(held).status_code == 409
        finally:
            logout.unlink(missing_ok=True)
        transfer.result().raise_for_status()
    assert client.get(held, headers=member).json() == {"state": "idle"}


def test_completed_viewer_returns_receipt_while_display_is_closing(
    client, built, tmp_path, monkeypatch
):
    import sys

    from test_personal_accounts import wait_for_file

    install_display(tmp_path, monkeypatch)
    closing, release = tmp_path / "closing", tmp_path / "release"
    (tmp_path / "Xvfb").write_text(
        f"#!{sys.executable}\nimport pathlib, signal, time\n"
        "def stop(*args):\n"
        f" pathlib.Path({str(closing)!r}).touch()\n"
        f" while not pathlib.Path({str(release)!r}).exists(): time.sleep(.01)\n"
        " raise SystemExit\n"
        "signal.signal(signal.SIGTERM, stop)\nprint(101, flush=True)\nsignal.pause()\n"
    )
    capture = tmp_path / "import"
    capture.write_text("#!/bin/sh\nexit 1\n")
    capture.chmod(0o755)
    viewer = built + "/viewer"
    attempt = client.post(viewer).raise_for_status().json()["attempt"]
    try:
        wait_for_file(closing)
        assert client.get(viewer).raise_for_status().json()["state"] == "signed-in"
        assert client.get(f"{viewer}/{attempt}/frame").raise_for_status().json() == {
            "state": "signed-in"
        }
    finally:
        release.touch()
