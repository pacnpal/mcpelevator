"""Run as the standard image command with a disposable data volume and no published ports.

python tests/account_setup_fixtures/viewer_smoke.py

On a disposable desktop with a browser, unlocked vault and built SPA, pass --desktop.

A real rendered dashboard drives the packaged viewer and Chromium. The upstream
sign-in page and GraphQL API are synthetic. The checkout/build uses its normal
Git remote and npm registry unless an operator supplies an offline mirror.
"""

import argparse
import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1]
LIST_TOOL = "giftful_list_lists"
GROUP = "personal-qualification"


def wait_for_server(api, server, *, previous_pid=None):
    deadline = time.monotonic() + 60
    while True:
        row = api.get(server).raise_for_status().json()
        if row["state"] == "running" and row["pid"] != previous_pid:
            return row["pid"]
        assert time.monotonic() < deadline, f"Serving process stayed {row['state']}"
        time.sleep(0.1)


def mint(api, scope, control_token=None):
    return (
        api.post(
            "/tokens",
            headers=bearer(control_token) if control_token else None,
            json={"name": "Qualification", "scope": scope},
        )
        .raise_for_status()
        .json()["token"]
    )


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def read_lists(base, slug, owner_token, group_token, expected):
    async def read():
        targets = (
            (f"/s/{slug}/mcp", LIST_TOOL, bearer(owner_token)),
            (
                f"/g/{GROUP}/mcp",
                f"{slug}_{LIST_TOOL}",
                {**bearer(group_token), "X-MCPE-Owner-Token": owner_token},
            ),
        )
        for path, tool, headers in targets:
            async with Client(
                StreamableHttpTransport(base + path, headers=headers)
            ) as peer:
                result = await peer.call_tool(tool, {}, raise_on_error=False)
            if expected is None:
                assert (
                    result.is_error
                    and "Giftful login required" in result.content[0].text
                ), path
            else:
                assert not result.is_error, f"{path} did not return a personal list"
                assert json.loads(result.content[0].text)["lists"] == expected, path

    asyncio.run(read())


def create_owner(api, name):
    user = (
        api.post(
            "/users",
            json={
                "name": name,
                "role": "member",
                "local_runners": True,
            },
        )
        .raise_for_status()
        .json()
    )
    token = (
        api.post(f"/users/{user['id']}/credentials").raise_for_status().json()["token"]
    )
    return user["id"], token


def bootstrap_owner(api):
    admin_token = mint(api, "control")
    _, owner_token = create_owner(api, "First owner")
    api.headers.update(bearer(admin_token))
    api.patch(
        "/settings",
        json={"control_plane_auth": "always", "default_auth_provider": "bearer"},
    ).raise_for_status()
    return owner_token


def install(api, doc, root, owner_token, fixture_owner, desktop):
    headers = bearer(owner_token)
    server = (
        api.post(
            "/servers",
            headers=headers,
            json={
                "name": f"Giftful {fixture_owner}",
                "runner": doc["runner"],
                "command": doc["runtime"][0],
                "args": doc["runtime"][1:],
                "repo_url": doc["repo_url"],
                "repo_ref": doc["repo_ref"],
                "post_clone_script": doc["build"],
                "env": {
                    "FIXTURE_DESKTOP": "1" if desktop else "0",
                    "FIXTURE_FAULT_FILE": str(root / f"{fixture_owner}.fault"),
                    "FIXTURE_OWNER": fixture_owner,
                    "FIXTURE_OFFLINE_FILE": str(root / f"{fixture_owner}.offline"),
                    "FIXTURE_REQUEST_LOG": str(root / f"{fixture_owner}.requests"),
                    "NODE_OPTIONS": f"--import={HERE.joinpath('giftful-api.mjs').as_uri()} --require={HERE / 'viewer-page.cjs'}",
                },
            },
        )
        .raise_for_status()
        .json()
    )
    path = f"/servers/{server['id']}"
    with httpx.Client(
        base_url=str(api.base_url).rstrip("/"),
        headers=headers,
        timeout=600,
        trust_env=False,
    ) as owner:
        setup = path + "/account-setup"
        if not desktop:
            assert owner.get(setup).raise_for_status().json()["dashboard_viewer"]
        assert (
            owner.post(setup + "/build").raise_for_status().json()["state"] == "built"
        )
        checkout = root / "repos" / server["id"]
        assert (
            subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=checkout, text=True
            ).strip()
            == doc["repo_ref"]
        )
        return server, mint(owner, server["id"])


def sign_in(root, base, server, control_token, desktop):
    subprocess.run(
        [
            "node",
            str(HERE / "viewer-dashboard.cjs"),
            base,
            server["id"],
            "desktop" if desktop else "viewer",
        ],
        cwd=root / "repos" / server["id"],
        input=control_token.encode(),
        check=True,
        timeout=90,
    )


def action(api, server, control_token, action, state):
    response = (
        api.post(
            f"/servers/{server['id']}/account-setup/{action}",
            headers=bearer(control_token),
        )
        .raise_for_status()
        .json()
    )
    assert response["state"] == state, response
    return response


def check_offline_verification(api, root, server, owner):
    request_log = root / "first.requests"
    before = request_log.read_text()
    report = (
        api.post(f"/servers/{server['id']}/diagnostics", headers=bearer(owner))
        .raise_for_status()
        .json()
    )
    assert report["readiness"] == {"build": "built", "account": "unchecked"}
    assert report["can_verify_account"] and request_log.read_text() == before

    offline = root / "first.offline"
    offline.touch()
    try:
        result = action(api, server, owner, "verify", "inconclusive")
        assert result["remedy"] == "Check the upstream connection and verify again."
        assert request_log.read_text() == before + "RefreshToken\n"
    finally:
        offline.unlink()
    action(api, server, owner, "verify", "verified")
    print(
        "offline verification remained inconclusive and preserved the account",
        flush=True,
    )


def wait_for(test, message, seconds=20):
    deadline = time.monotonic() + seconds
    while not test():
        assert time.monotonic() < deadline, message
        time.sleep(0.1)


def check_private_attempt(api, server, owner, *, expire=False):
    endpoint = f"/servers/{server['id']}/account-setup/viewer"
    headers = bearer(owner)
    before = set(Path("/tmp/.X11-unix").glob("X*"))
    attempt = api.post(endpoint, headers=headers).raise_for_status().json()["attempt"]
    path = f"{endpoint}/{attempt}"

    def frame():
        return api.get(path + "/frame", headers=headers).raise_for_status().json()

    wait_for(lambda: frame().get("jpeg"), "Private display did not produce a frame")
    assert set(Path("/tmp/.X11-unix").glob("X*")) - before, "Missing private X socket"
    if expire:
        wait_for(lambda: frame()["state"] == "expired", "Viewer did not expire")
        assert frame() == {"state": "expired"}
        assert (
            api.post(
                path + "/input", json={"key": "Enter"}, headers=headers
            ).status_code
            == 409
        )
    else:
        assert api.delete(path, headers=headers).status_code == 204
        assert api.get(endpoint, headers=headers).raise_for_status().json() == {
            "state": "idle"
        }
        assert api.get(path + "/frame", headers=headers).status_code == 404
    wait_for(
        lambda: set(Path("/tmp/.X11-unix").glob("X*")) == before,
        "Private X socket was left behind",
    )
    action(api, server, owner, "verify", "sign-in-required")
    if expire:
        print(
            "viewer expiry retired its frame and input and cleaned up its X socket",
            flush=True,
        )
    else:
        print(
            "viewer cancel retired its attempt and cleaned up its X socket", flush=True
        )


def check_provider_faults(api, root, server, owner):
    fault = root / "first.fault"
    try:
        fault.write_text("browser")
        browser = action(api, server, owner, "login", "missing-browser")
        assert (
            browser["remedy"]
            == "Install a supported Chromium browser on the serving machine."
        )
        fault.write_text("vault")
        vault = action(api, server, owner, "verify", "vault-unavailable")
        assert vault["remedy"].startswith("Unlock or enable the OS credential vault")
    finally:
        fault.unlink(missing_ok=True)
    action(api, server, owner, "verify", "sign-in-required")
    print("browser and vault failures produced distinct setup remedies", flush=True)


def run_smoke(root, desktop, expiry):
    manifest = BACKEND / "sdk/examples/giftful/desktop.json"
    doc = json.loads(manifest.read_bytes())
    mount = root / "plugins/giftful"
    mount.mkdir(parents=True)
    shutil.copyfile(manifest, mount / "desktop.json")
    env = {
        **os.environ,
        "MCPE_DATA_DIR": str(root),
        "MCPE_HOST": "127.0.0.1",
        "MCPE_CONTROL_MCP": "false",
        "MCPE_CATALOG_MIRROR": "false",
    }
    env.setdefault("MCPE_FRONTEND_DIR", str(BACKEND.parent / "frontend/build"))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    base = f"http://127.0.0.1:{listener.getsockname()[1]}"
    gateway_command = [sys.executable, "-m", "uvicorn"]
    if expiry:
        gateway_command = [
            sys.executable,
            "-c",
            (
                "from app.account_setup import viewer; viewer.ATTEMPT_SECONDS = 8; "
                "from uvicorn import main; main()"
            ),
        ]
    with (
        listener,
        subprocess.Popen(
            [
                *gateway_command,
                "app.main:app",
                "--fd",
                str(listener.fileno()),
                "--no-access-log",
            ],
            cwd=BACKEND,
            env=env,
            pass_fds=(listener.fileno(),),
        ) as gateway,
        httpx.Client(base_url=base + "/api", timeout=600, trust_env=False) as api,
    ):
        try:
            for _ in range(200):
                try:
                    health = api.get("/health")
                    if health.is_success:
                        break
                except httpx.TransportError:
                    pass
                assert gateway.poll() is None, "gateway failed to start"
                time.sleep(0.1)
            else:
                raise AssertionError("Gateway did not become healthy")
            print(
                f"MCP Elevator {health.json()['version']}; Giftful {doc['repo_ref']}",
                flush=True,
            )
            pin = next(
                p
                for p in api.get("/settings/plugins").json()
                if p["namespace"] == "giftful"
            )
            api.put(
                "/settings/plugins/giftful/desktop/approval",
                json={k: pin[k] for k in ("digest", "grants")},
            ).raise_for_status()
            first_owner = bootstrap_owner(api)
            first, first_token = install(api, doc, root, first_owner, "first", desktop)
            if expiry:
                check_private_attempt(api, first, first_owner, expire=True)
                return
            if not desktop:
                check_private_attempt(api, first, first_owner)
                check_provider_faults(api, root, first, first_owner)
            second_id, second_owner = create_owner(api, "Second owner")
            second, second_token = install(
                api, doc, root, second_owner, "second", desktop
            )
            first_path, second_path = (
                f"/servers/{row['id']}" for row in (first, second)
            )
            sign_in(root, base, first, first_owner, desktop)
            check_offline_verification(api, root, first, first_owner)
            action(api, first, first_owner, "start", "starting")
            sign_in(root, base, second, second_owner, desktop)
            action(api, second, second_owner, "verify", "verified")
            action(api, second, second_owner, "start", "starting")

            first_pid = wait_for_server(api, first_path)
            wait_for_server(api, second_path)
            group = f"/groups/{GROUP}"
            members = {"members": [first["id"], second["id"]]}
            api.put(group, json=members).raise_for_status()
            group_token = mint(api, f"group:{GROUP}")
            first_list = [{"id": 83, "name": "Synthetic owner list"}]
            second_list = [{"id": 84, "name": "Synthetic second owner list"}]
            read_lists(base, first["slug"], first_token, group_token, first_list)
            read_lists(base, second["slug"], second_token, group_token, second_list)

            api.post(
                first_path + "/restart", headers=bearer(first_owner)
            ).raise_for_status()
            first_pid = wait_for_server(api, first_path, previous_pid=first_pid)
            api.put(group, json=members).raise_for_status()
            read_lists(base, first["slug"], first_token, group_token, first_list)
            print("stock HTTP MCP direct and grouped reads passed", flush=True)

            receipt = action(api, first, first_owner, "disconnect", "disconnected")
            assert receipt["remedy"] == (
                "Disconnected on this machine. Upstream revocation is unconfirmed."
            )
            action(api, first, first_owner, "verify", "sign-in-required")
            # Enable deliberately bypasses the setup Start action's verification gate.
            # The fresh bridge must reject list calls at Giftful's own login boundary.
            api.post(
                first_path + "/enable", headers=bearer(first_owner)
            ).raise_for_status()
            first_pid = wait_for_server(api, first_path, previous_pid=first_pid)
            api.put(group, json=members).raise_for_status()
            read_lists(base, first["slug"], first_token, group_token, None)
            read_lists(base, second["slug"], second_token, group_token, second_list)
            print(
                "standalone Disconnect refused both routes and preserved the second owner",
                flush=True,
            )

            # Reconnect the first owner before exercising transfer as a separate action.
            api.post(
                first_path + "/disable", headers=bearer(first_owner)
            ).raise_for_status()
            sign_in(root, base, first, first_owner, desktop)
            action(api, first, first_owner, "verify", "verified")
            action(api, first, first_owner, "start", "starting")
            first_pid = wait_for_server(api, first_path, previous_pid=first_pid)
            api.put(group, json=members).raise_for_status()
            read_lists(base, first["slug"], first_token, group_token, first_list)
            transferred = (
                api.patch(first_path, json={"owner_id": second_id})
                .raise_for_status()
                .json()
            )
            assert transferred["owner_id"] == second_id and not transferred["enabled"]
            action(api, first, second_owner, "build", "built")
            action(api, first, second_owner, "verify", "sign-in-required")
            new_token = mint(api, first["id"], second_owner)
            api.post(
                first_path + "/enable", headers=bearer(second_owner)
            ).raise_for_status()
            wait_for_server(api, first_path, previous_pid=first_pid)
            api.put(group, json=members).raise_for_status()
            read_lists(base, first["slug"], new_token, group_token, None)
            read_lists(base, second["slug"], second_token, group_token, second_list)
            print(
                "transfer left the new owner signed out and preserved the second owner",
                flush=True,
            )
            print(
                f"{doc['repo_ref']} {'desktop' if desktop else 'private viewer with reconnect'}"
            )
        finally:
            gateway.terminate()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--desktop", action="store_true")
    mode.add_argument("--viewer-expiry", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        run_smoke(Path(temp), args.desktop, args.viewer_expiry)
