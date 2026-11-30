"""Run the contribution parsers shipped alongside the publisher's locked SDK."""

import json
import os
import re
import subprocess
import tempfile
from importlib.metadata import distribution
from pathlib import Path


def verifier_checkout():
    if checkout := os.getenv("MCPE_VALIDATOR_HOST"):
        return Path(checkout).resolve()
    origin = json.loads(
        distribution("mcpelevator-recipe").read_text("direct_url.json") or "{}"
    )
    revision = origin.get("vcs_info", {}).get("commit_id", "")
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError(
            "For an SDK installed from a wheel, set MCPE_VALIDATOR_HOST to the matching gateway checkout"
        )
    cache = Path(os.getenv("XDG_CACHE_HOME", Path.home() / ".cache")) / "mcpe-publisher"
    cache.mkdir(parents=True, exist_ok=True)
    host = cache / revision
    if not host.is_dir():
        with tempfile.TemporaryDirectory(dir=cache) as temp:
            tree = Path(temp) / "host"
            subprocess.run(["git", "init", "-q", str(tree)], check=True)
            subprocess.run(
                [
                    "git",
                    "fetch",
                    "-q",
                    "--depth=1",
                    "https://github.com/mcpelevator/mcpelevator.git",
                    revision,
                ],
                cwd=tree,
                check=True,
            )
            subprocess.run(
                ["git", "checkout", "-q", "--detach", "FETCH_HEAD"],
                cwd=tree,
                check=True,
            )
            try:
                tree.rename(host)
            except OSError:
                if not host.is_dir():
                    raise
    actual = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=host, text=True
    ).strip()
    if actual != revision:
        raise ValueError("Cached package verifier has an unexpected revision")
    return host


def check_package(data, doc):
    # The verifier inspects JSON and embedded worker source as data.
    backend = verifier_checkout() / "backend"
    inspect = """import sys
sys.path.insert(0, sys.argv[1])
from app.plugins.distribution import inspect_package
_, info = inspect_package(sys.stdin.buffer.read())
if (info.id, info.version) != tuple(sys.argv[2:]):
    sys.exit("Packed identity or version differs from YAML")
"""
    subprocess.run(
        [
            "uv",
            "run",
            "--project",
            str(backend),
            "--frozen",
            "--no-dev",
            "python",
            "-I",
            "-c",
            inspect,
            str(backend),
            f"{doc['namespace']}/{doc['name']}",
            doc["version"],
        ],
        cwd=backend,
        input=data,
        check=True,
    )
