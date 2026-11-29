"""Paired loopback MCP call and activation measurements for a one-step published workflow."""

import argparse
import asyncio
import json
import subprocess
import sys
from importlib import import_module
from math import ceil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

import plugin_call_counts as probe

gateway = import_module("qualify-connection-diagnosis")
SDK = gateway.BACKEND / "sdk"
PLAIN = """from fastmcp import FastMCP
server = FastMCP("plain")
@server.tool
def run_workflow(text: str) -> str:
    return "Reviewed " + text.strip()
server.run()
"""


def pack(project, example, language):
    folder = SDK / "examples" / example
    cli, source = (
        ("python/env/bin/mcpe-recipe", "plugin.py")
        if language == "python"
        else ("typescript/node_modules/.bin/mcpe-recipe", "plugin.mts")
    )
    return json.loads(
        subprocess.check_output(
            [project / cli, "pack-blueprint", folder / "manifest.json", folder / source]
        )
    )


def check_workers(project):
    sys.path.insert(0, str(gateway.BACKEND))
    from app.plugins.blueprints import Worker
    from app.plugins.worker import invoke

    python = project / "python/env/bin/python"
    metadata = subprocess.check_output(
        [
            python,
            "-c",
            "from importlib.metadata import metadata; print(metadata('mcpelevator-recipe')['Requires-Python'])",
        ],
        text=True,
    ).strip()
    npm = json.loads(
        (project / "typescript/node_modules/@mcpelevator/recipe/package.json").read_text()
    )
    report = {
        "requires_python": metadata,
        "engines_node": npm.get("engines", {}).get("node"),
    }
    for language, binary in (("python", python), ("typescript", "node")):
        worker = Worker.model_validate(pack(project, "text-formatter", language)["worker"])
        inputs = {"step": "org.words/format", "input": {"value": " sample ", "prefix": "Reviewed "}}
        # Point the host's Python worker launcher at the SDK interpreter under test.
        with patch.object(sys, "executable", str(python)):
            result = asyncio.run(
                invoke(worker, "workflow.invoke", inputs, str, request_id="qualify")
            )
        assert result == "Reviewed sample"
        report[language] = subprocess.check_output([binary, "--version"], text=True).strip()
    return report


def targets(api, data, project):
    # Use the same approval, preview and commit as the stock-client acceptance case.
    sys.path.insert(0, str(gateway.BACKEND / "tests"))
    from test_workflow_builder import install_pair, node, publish

    def mount(example, language):
        bundle = pack(project, example, language)
        dest = data / "plugins" / bundle["id"] / (bundle["name"] + ".json")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(bundle))

    install_pair(api, mount)
    approved = publish(api, node())
    plain = (
        api.post(
            "/api/servers",
            json={
                "name": "Plain",
                "runner": "command",
                "command": sys.executable,
                "args": ["-c", PLAIN],
                "auth_provider": "bearer",
                "enabled": False,
            },
        )
        .raise_for_status()
        .json()
    )
    result = []
    for name, server in (("plain", plain), ("approved", approved)):
        assert server["auth"] == "bearer"
        token = api.post(
            "/api/tokens", json={"name": name, "scope": server["id"]}
        ).raise_for_status()
        result.append((name, server, {"Authorization": "Bearer " + token.json()["token"]}))
    return result


async def call_block(url, headers, name, count, folder):
    times = []
    async with gateway.mcp_connection(url, "2026-07-28", headers) as client:
        for i in range(-2, count):
            with probe.sample(folder if i >= 0 else None, f"{name}-{i}"):
                start = perf_counter()
                result = await client.call_tool("run_workflow", {"text": f" sample {i} "})
                elapsed = round((perf_counter() - start) * 1000, 3)
            assert not result.is_error and result.content[0].text == f"Reviewed sample {i}"
            if i >= 0:
                times.append(elapsed)
    return times


def measure(api, data, project, rounds, calls, folder):
    pair = targets(api, data, project)
    if folder:
        with probe.sample(folder, "control"):
            api.post(
                "/api/tokens", json={"name": "write control", "scope": "all"}
            ).raise_for_status()
    readings = {name: {"activation_ms": [], "call_ms": []} for name, *_ in pair}
    for i in range(rounds):
        order = reversed(pair) if i % 2 else pair
        for name, server, headers in order:
            path = "/api/servers/" + server["id"]
            route = "/s/" + server["slug"] + "/mcp"
            start = perf_counter()
            api.post(path + "/enable").raise_for_status()
            try:
                gateway.wait_state(api, path, "running")
                readings[name]["activation_ms"].append(round((perf_counter() - start) * 1000, 3))
                assert api.post(route, headers={"Authorization": ""}, json={}).status_code == 401
                url = str(api.base_url).rstrip("/") + route
                readings[name]["call_ms"].extend(
                    asyncio.run(call_block(url, headers, name, calls, folder))
                )
            finally:
                api.post(path + "/disable").raise_for_status()
                gateway.wait_state(api, path, "stopped")
    return readings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--packs-only", action="store_true", help="exercise both installed SDK workers"
    )
    modes.add_argument(
        "--counts", action="store_true", help="one instrumented round (CPython 3.12+)"
    )
    parser.add_argument("--rounds", default=5, type=int)
    parser.add_argument("--calls", default=8, type=int)
    args = parser.parse_args()
    if min(args.rounds, args.calls) < 1:
        parser.error("--rounds and --calls must be positive")
    with TemporaryDirectory(prefix="plugin-qualification-") as directory:
        work = Path(directory)
        folder = probe.active_directory
        if args.counts and folder is None:
            if not hasattr(sys, "monitoring"):
                parser.error("--counts requires CPython 3.12+")
            probe.run_instrumented(Path(__file__).resolve(), sys.argv[1:], work)
            return
        subprocess.run(
            ["bash", SDK / "tests/workflows/install.sh", work],
            stdout=sys.stderr,
            check=True,
        )
        if args.packs_only:
            print(json.dumps(check_workers(work)))
            return
        with gateway.gateway() as (api, data):
            readings = measure(api, data, work, 1 if folder else args.rounds, args.calls, folder)
        if folder:
            probe.verify(folder, args.calls)
        else:
            for name, metrics in readings.items():
                for metric, values in metrics.items():
                    print(
                        json.dumps(
                            {
                                "target": name,
                                "metric": metric,
                                "n": len(values),
                                "median": median(values),
                                "p95": sorted(values)[ceil(0.95 * len(values)) - 1],
                                "samples": values,
                            }
                        )
                    )


if __name__ == "__main__":
    main()
