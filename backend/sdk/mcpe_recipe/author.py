"""Local scaffolds and offline wire fixtures for the installed Python SDK."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def worker_adapter(document, filename):
    """Adapter bytes are part of the approved package digest."""
    contributions = document.get("contributes")
    if isinstance(contributions, list) and any(
        isinstance(entry, dict) and entry.get("point") == "exposure.controller@1"
        and entry.get("continuationVersion") == 1 for entry in contributions
    ):
        filename = filename.replace("worker.", "worker_continuation_v1.")
    return Path(__file__).with_name(filename).read_text(encoding="utf-8")


def scaffold(directory: Path, template: str) -> None:
    names = (
        ["recipe.json"]
        if template == "recipe"
        else ["manifest.json", "plugin.py", "fixture.json"]
    )
    source = Path(__file__).with_name("starters") / template
    samples = {name: (source / name).read_bytes() for name in names}
    directory.mkdir(parents=True, exist_ok=True)
    created = []
    try:
        for name, content in samples.items():
            path = directory / name
            with path.open("xb") as dest:
                created.append(path)
                dest.write(content)
    except OSError:
        for path in created:
            path.unlink(missing_ok=True)
        raise


def run_fixture(bundle: Path, fixture: Path) -> None:
    worker = json.loads(bundle.read_text(encoding="utf-8"))["worker"]
    if worker["runtime"] != "python":
        raise ValueError("Expected a packed Python worker")
    cases = json.loads(fixture.read_text(encoding="utf-8"))
    if not isinstance(cases, list) or not cases:
        raise ValueError("Expected at least one request/response pair")
    wire = "".join(json.dumps(case["request"]) + "\n" for case in cases)
    with TemporaryDirectory() as directory:
        source = Path(directory) / "plugin.py"
        source.write_text(worker["source"], encoding="utf-8")
        try:
            result = subprocess.run(
                [sys.executable, "-I", str(source)],
                cwd=directory,
                env={},
                input=wire,
                encoding="utf-8",
                check=False,
                capture_output=True,
                timeout=15,
            )
        except subprocess.TimeoutExpired:
            raise ValueError("Worker fixture timed out") from None
    if result.returncode:
        raise ValueError(
            f"Worker exited with {result.returncode}: {result.stderr[-2048:]}"
        )
    lines = result.stdout.splitlines()
    if len(lines) != len(cases):
        raise ValueError(f"Expected {len(cases)} responses, received {len(lines)}")
    for case, line in zip(cases, lines):
        expected = json.dumps(case["response"], sort_keys=True)
        if json.dumps(json.loads(line), sort_keys=True) != expected:
            raise ValueError(
                f"{case['request']['method']}: response differs from fixture"
            )
