"""Run as the standard image command with a disposable data volume and no published ports.

python tests/account_setup_fixtures/viewer_smoke.py

On a disposable desktop with a browser, unlocked vault and built SPA, pass --desktop.

A real rendered dashboard drives the packaged viewer and Chromium. The upstream
sign-in page and GraphQL API are synthetic. The checkout/build uses its normal
Git remote and npm registry unless an operator supplies an offline mirror.
"""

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

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1]


def read_serving_list(api, server):
    deadline = time.monotonic() + 60
    while api.get(server).json()["state"] != "running":
        assert time.monotonic() < deadline, "Serving process did not become ready"
        time.sleep(0.1)
    reply = api.post(server + "/tools/giftful_list_lists/call", json={"arguments": {}})
    reply.raise_for_status()
    assert json.loads(reply.json()["content"][0]["text"])["lists"] == [
        {"id": 83, "name": "Synthetic owner list"}
    ]


def bootstrap_owner(api):
    """Bootstrap on trusted loopback, then run setup as a named local-runner member."""
    admin = (
        api.post("/tokens", json={"name": "Smoke bootstrap", "scope": "control"})
        .raise_for_status()
        .json()["token"]
    )
    user = (
        api.post(
            "/users",
            json={
                "name": "Giftful smoke owner",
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
    api.patch(
        "/settings",
        headers={"Authorization": f"Bearer {admin}"},
        json={"control_plane_auth": "always"},
    ).raise_for_status()
    api.headers["Authorization"] = f"Bearer {token}"
    return token


def run_smoke(root, desktop):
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
    with (
        listener,
        subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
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
                    if api.get("/health").is_success:
                        break
                except httpx.TransportError:
                    pass
                assert gateway.poll() is None, "gateway failed to start"
                time.sleep(0.1)
            pin = next(
                p
                for p in api.get("/settings/plugins").json()
                if p["namespace"] == "giftful"
            )
            api.put(
                "/settings/plugins/giftful/desktop/approval",
                json={k: pin[k] for k in ("digest", "grants")},
            ).raise_for_status()
            owner_token = bootstrap_owner(api)
            response = api.post(
                "/servers",
                json={
                    "name": "Synthetic Giftful",
                    "runner": doc["runner"],
                    "command": doc["runtime"][0],
                    "args": doc["runtime"][1:],
                    "repo_url": doc["repo_url"],
                    "repo_ref": doc["repo_ref"],
                    "post_clone_script": doc["build"],
                    "env": {
                        "FIXTURE_DESKTOP": "1" if desktop else "0",
                        "NODE_OPTIONS": f"--import={HERE.joinpath('giftful-api.mjs').as_uri()} --require={HERE / 'viewer-page.cjs'}",
                    },
                },
            )
            response.raise_for_status()
            server_id = response.json()["id"]
            setup = f"/servers/{server_id}/account-setup"
            if not desktop:
                assert api.get(setup).json().get("dashboard_viewer"), (
                    "standard image lacks private browser/viewer"
                )
            assert api.post(setup + "/build").json()["state"] == "built"
            checkout = root / "repos" / server_id
            subprocess.run(
                [
                    "node",
                    str(HERE / "viewer-dashboard.cjs"),
                    base,
                    server_id,
                    "desktop" if desktop else "viewer",
                ],
                cwd=checkout,
                input=owner_token.encode(),
                check=True,
                timeout=90,
            )
            assert api.post(setup + "/verify").json()["state"] == "verified"
            server = f"/servers/{server_id}"
            assert api.post(setup + "/start").json()["state"] == "starting"
            read_serving_list(api, server)
            api.post(server + "/restart").raise_for_status()
            read_serving_list(api, server)
            assert api.post(setup + "/disconnect").json()["state"] == "disconnected"
            assert api.post(setup + "/verify").json()["state"] == "sign-in-required"
            print(
                f"{doc['repo_ref']} {'desktop' if desktop else 'private viewer with reconnect'}: "
                "browser sign-in, vault verification, two serving-process reads and logout passed"
            )
        finally:
            gateway.terminate()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        run_smoke(Path(temp), "--desktop" in sys.argv)
