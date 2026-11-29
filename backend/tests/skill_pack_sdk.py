"""Install each published SDK artifact in an independent author directory."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

SDK = Path(__file__).parents[1] / "sdk"
EXAMPLE = SDK / "examples/shift-checklist"


@pytest.fixture(scope="session", params=["python", "typescript"])
def skill_cli(request, tmp_path_factory):
    project = tmp_path_factory.mktemp(request.param)
    env = {
        **os.environ,
        "UV_CACHE_DIR": str(project / "uv"),
        "npm_config_cache": str(project / "npm"),
    }

    def run(*command):
        subprocess.run(command, env=env, cwd=project, check=True)

    if request.param == "python":
        run("uv", "build", "--offline", "--wheel", SDK, "-o", project)
        run("uv", "venv", "--offline", "--python", sys.executable, "env")
        run(
            "uv",
            "pip",
            "install",
            "--offline",
            "--python",
            "env/bin/python",
            next(project.glob("*.whl")),
        )
        return project / "env/bin/mcpe-recipe"
    run("npm", "pack", SDK, "--offline")
    run(
        "npm",
        "install",
        "--offline",
        "--ignore-scripts",
        "--no-audit",
        "--no-fund",
        next(project.glob("*.tgz")),
    )
    return project / "node_modules/.bin/mcpe-recipe"
