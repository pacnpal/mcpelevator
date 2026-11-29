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
TOOL_RESULTS = ("tools-call-simple-text", "tools-call-error")
DIRECT = ("direct",)
SERVING = ("direct", "group")
REMOTE = ("remote-bridge",)
SELECTED = {
    LEGACY: {
        "server": {"server-initialize": SERVING, "tools-list": SERVING, "ping": SERVING,
                   **dict.fromkeys(TOOL_RESULTS, DIRECT)},
        "client": {"initialize": REMOTE, "tools_call": REMOTE},
    },
    MODERN: {
        "server": {"tools-list": SERVING, **dict.fromkeys(TOOL_RESULTS, DIRECT)},
        "client": {"tools_call": REMOTE, "request-metadata": REMOTE},
    },
}


def selected_runs():
    return [
        (version, role, scenario, target)
        for version, roles in SELECTED.items()
        for role, scenarios in roles.items()
        for scenario, targets in scenarios.items()
        for target in targets
    ]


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
                "selected": list(selected),
                "targets": selected,
                "required_unselected": [name for name in required if name not in selected],
            }
    return {"referee": pin, "revisions": revisions}


async def exercise(url, version, scenario):
    async with qualification.mcp_connection(url, version) as client:
        names = [tool.name for tool in (await client.list_tools()).tools]
        if scenario in ("initialize", "request-metadata"):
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
    if scenario == "request-metadata":
        anchors = {"sep-2575-http-client-sends-version-header", "sep-2575-client-populates-meta",
                   "sep-2575-http-version-header-matches-meta", "sep-2575-client-retry-supported-version"}
        return anchors <= {c["id"] for c in checks if c["status"] == "SUCCESS"}
    anchor = {"initialize": "mcp-client-initialization", "tools_call": "tool-add-numbers"}.get(
        scenario, scenario,
    )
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
    if scenario in TOOL_RESULTS:
        result = details.get("result", {})
        content = result.get("content", [])
        if not any(c["id"] == "wire-schema-valid" and c["status"] == "SUCCESS" for c in checks):
            return False
        if scenario == "tools-call-error":
            return result.get("isError") is True and any(
                "This tool intentionally returns an error for testing" in item.get("text", "")
                for item in content if item.get("type") == "text"
            )
        return not result.get("isError") and content == [
            {"type": "text", "text": "This is a simple text response for testing."},
        ]
    return True


def start_stdio(client, name, peer, **settings):
    server = client.post("/api/servers", json={
        "name": name, "runner": "command", "command": sys.executable,
        "args": [str(peer)], "enabled": True, "auth_provider": "none", **settings,
    }).raise_for_status().json()
    qualification.wait_state(client, f"/api/servers/{server['id']}", "running")
    return server


def run(referee, runs):
    script = Path(__file__).resolve()
    executable = referee / "dist/index.js"
    if not executable.is_file():
        raise SystemExit(f"Build the pinned referee first: {executable}")
    results = []
    with qualification.gateway() as (client, work):
        base = str(client.base_url).rstrip("/")
        env = {**os.environ, "QUAL_GATEWAY": base, "QUAL_AUTH": client.headers["authorization"],
               "QUAL_PYTHON": sys.executable, "QUAL_DRIVER": str(script)}
        if any(role == "server" and scenario not in TOOL_RESULTS for _, role, scenario, _ in runs):
            server = start_stdio(client, "Official stdio", qualification.STDIO,
                                 tool_overrides={"ping": {"description": "Return the fixture's pong text."}})
            if any(target == "group" for _, _, _, target in runs):
                client.put("/api/groups/official", json={"members": [server["id"]]}).raise_for_status()
        if any(scenario in TOOL_RESULTS for _, _, scenario, _ in runs):
            start_stdio(client, "Official tool results",
                        qualification.BACKEND / "tests" / "referee_stdio_fixture.py")
        for version, role, scenario, target in runs:
            if role == "client":
                args = ["--command", 'exec "$QUAL_PYTHON" "$QUAL_DRIVER" --client-hop']
            else:
                path = ("/g/official/mcp" if target == "group"
                        else "/s/official-tool-results/mcp" if scenario in TOOL_RESULTS
                        else "/s/official-stdio/mcp")
                args = ["--url", base + path]
            with TemporaryDirectory(dir=work) as out:
                status = subprocess.run(
                    ["node", executable, role, *args, "--scenario", scenario,
                     "--spec-version", version, "--timeout", "45000", "--output-dir", out],
                    env=env, cwd=out, timeout=75, stdout=sys.stderr,
                ).returncode
                files = list(Path(out).glob("*/checks.json"))
                checks = json.loads(files[0].read_text()) if len(files) == 1 else []
            passed = (status == 0 and scenario_check(checks, scenario, target, version)
                      and all(c["status"] not in ("WARNING", "FAILURE") for c in checks))
            results.append({"revision": version, "role": role, "scenario": scenario,
                            "target": target, "passed": passed, "referee_exit": status,
                            "checks": [[c["id"], c["status"]] for c in checks]})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--run", action="store_true")
    mode.add_argument("--case", nargs=4, metavar=("REVISION", "ROLE", "SCENARIO", "TARGET"),
                      help="Run one selected scenario and route.")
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
        runs = selected_runs()
        if args.case:
            case = tuple(args.case)
            if case not in runs:
                parser.error("case is outside the selected qualification profiles")
            runs = [case]
        results = run(referee, runs)
        print(json.dumps({"referee": selection["referee"], "results": results}, indent=2))
        if not all(row["passed"] for row in results):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
