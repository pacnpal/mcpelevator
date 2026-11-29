"""Run a small ordinary MCP selection against the gateway using a built referee checkout."""

import argparse
import asyncio
from importlib import import_module
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx

import yaml

qualification = import_module("qualify-connection-diagnosis")
LEGACY = "2025-11-25"
MODERN = "2026-07-28"
SELECTED = {
    LEGACY: {"server": ["server-initialize", "tools-list"], "client": ["initialize", "tools_call"]},
    MODERN: {"server": ["tools-list"], "client": ["tools_call"]},
}


def plan(referee):
    pin = qualification.MATRIX["official_conformance"]["commit"]
    head = subprocess.check_output(["git", "-C", referee, "rev-parse", "HEAD"], text=True).strip()
    if head != pin:
        raise SystemExit(f"Expected official referee {pin}, found {head}")
    revisions = {}
    for version, roles in SELECTED.items():
        manifest = yaml.safe_load((referee / f"requirements/{version}.yaml").read_text())
        revisions[version] = {"not_scored": manifest["not_scored"]}
        for role, selected in roles.items():
            required = manifest[role]
            assert set(selected) <= set(required)
            revisions[version][role] = {
                "selected": selected,
                "required_unselected": [name for name in required if name not in selected],
            }
    return {"referee": pin, "revisions": revisions}


async def exercise(url, version, scenario):
    async with qualification.mcp_connection(url, version) as client:
        names = [tool.name for tool in (await client.list_tools()).tools]
        if scenario == "initialize":
            assert names == []
        else:
            assert "add_numbers" in names
            result = await client.call_tool("add_numbers", {"a": 2, "b": 3})
            assert not result.is_error
            assert [item.text for item in result.content] == ["The sum of 2 and 3 is 5"]


def client_hop(upstream):
    address = urlsplit(upstream)
    if (address.scheme != "http" or address.hostname not in ("127.0.0.1", "::1", "localhost")
            or address.port is None or address.username or address.password or address.query
            or address.fragment or address.path not in ("", "/", "/mcp")):
        raise SystemExit("Expected a loopback referee peer")
    version = os.environ["MCP_CONFORMANCE_PROTOCOL_VERSION"]
    scenario = os.environ["MCP_CONFORMANCE_SCENARIO"]
    assert scenario in SELECTED[version]["client"]
    base = os.environ["QUAL_GATEWAY"]
    with httpx.Client(base_url=base, headers={"Authorization": os.environ["QUAL_AUTH"]},
                      trust_env=False, timeout=25) as client:
        server = client.post("/api/servers", json={
            "name": f"Referee {version} {scenario}", "runner": "remote", "command": upstream,
            "args": ["streamable-http"], "enabled": True, "auth_provider": "none",
        }).raise_for_status().json()
        path = f"/api/servers/{server['id']}"
        try:
            qualification.wait_state(client, path, "running")
            asyncio.run(exercise(base + f"/s/{server['slug']}/mcp", version, scenario))
        finally:
            client.post(path + "/disable").raise_for_status()


def scenario_check(checks, scenario, target, version):
    anchor = {"server-initialize": "server-initialize", "initialize": "mcp-client-initialization",
              "tools_call": "tool-add-numbers", "tools-list": "tools-list"}[scenario]
    matching = [c for c in checks if c["id"] == anchor]
    if not matching or any(c["status"] != "SUCCESS" for c in matching):
        return False
    details = matching[0].get("details", {})
    if scenario == "initialize":
        return all(c["details"].get("protocolVersionSent") == version for c in matching)
    if scenario == "tools-list":
        return details.get("tools") == ["ping" if target == "direct" else "official-stdio_ping"]
    if scenario == "tools_call":
        return details.get("result") == 5 and any(
            c["id"] == "wire-schema-valid" and c["status"] == "SUCCESS" for c in checks
        )
    return True


def run(referee):
    script = Path(__file__).resolve()
    executable = referee / "dist/index.js"
    if not executable.is_file():
        raise SystemExit(f"Build the pinned referee first: {executable}")
    results = []
    with qualification.gateway() as (client, work):
        base = str(client.base_url).rstrip("/")
        env = {**os.environ, "QUAL_GATEWAY": base, "QUAL_AUTH": client.headers["authorization"],
               "QUAL_PYTHON": sys.executable, "QUAL_DRIVER": str(script)}
        server = client.post("/api/servers", json={
            "name": "Official stdio", "runner": "command", "command": sys.executable,
            "args": [str(qualification.STDIO)], "enabled": True, "auth_provider": "none",
            "tool_overrides": {"ping": {"description": "Return the fixture's pong text."}},
        }).raise_for_status().json()
        qualification.wait_state(client, f"/api/servers/{server['id']}", "running")
        client.put("/api/groups/official", json={"members": [server["id"]]}).raise_for_status()
        targets = {
            "server": {"direct": ["--url", base + "/s/official-stdio/mcp"],
                       "group": ["--url", base + "/g/official/mcp"]},
            "client": {"remote-bridge": ["--command", 'exec "$QUAL_PYTHON" "$QUAL_DRIVER" --client-hop']},
        }
        for version, roles in SELECTED.items():
            for role, scenarios in roles.items():
                for name in scenarios:
                    for target, args in targets[role].items():
                        with TemporaryDirectory(dir=work) as out:
                            status = subprocess.run(
                                ["node", executable, role, *args, "--scenario", name,
                                 "--spec-version", version, "--timeout", "45000", "--output-dir", out],
                                env=env, cwd=out, timeout=75, stdout=sys.stderr,
                            ).returncode
                            files = list(Path(out).glob("*/checks.json"))
                            checks = json.loads(files[0].read_text()) if len(files) == 1 else []
                        passed = (status == 0 and scenario_check(checks, name, target, version)
                                  and all(c["status"] not in ("WARNING", "FAILURE") for c in checks))
                        results.append({"revision": version, "role": role, "scenario": name,
                                        "target": target, "passed": passed, "referee_exit": status,
                                        "checks": [[c["id"], c["status"]] for c in checks]})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--run", action="store_true")
    mode.add_argument("--client-hop", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.client_hop:
        client_hop(args.client_hop)
        return
    referee = Path(os.environ["MCP_REFEREE"]).resolve()
    selection = plan(referee)
    if args.plan:
        print(json.dumps(selection, indent=2))
    else:
        results = run(referee)
        print(json.dumps({"referee": selection["referee"], "results": results}, indent=2))
        if not all(row["passed"] for row in results):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
