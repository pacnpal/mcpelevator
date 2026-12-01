"""Validate optional offline packages with the same trusted parsers as installation."""

import os
import subprocess
import tempfile
from pathlib import Path


def check_package(data, doc):
    if checkout := os.getenv("MCPE_VALIDATOR_HOST"):
        return check_with_gateway(Path(checkout).resolve() / "backend", data, doc)
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "clone", "--quiet", "--depth=1",
                        "https://github.com/mcpelevator/mcpelevator.git", tmp], check=True)
        check_with_gateway(Path(tmp) / "backend", data, doc)


def check_with_gateway(backend, data, doc):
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
