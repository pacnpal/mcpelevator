"""Count SQLite operations and private worker frames in a disposable qualification venv."""

import json
import site
import sqlite3
import sqlite3.dbapi2
import subprocess
import sys
import venv
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

active_directory = None


def run_instrumented(script, args, work):
    # -I publication runtimes ignore PYTHONPATH. Use a private interpreter whose
    # site-packages sees the same locked libraries and the probe at process start.
    env = work / "probe-env"
    venv.EnvBuilder(symlinks=True).create(env)
    python = env / "bin/python"
    purelib = subprocess.check_output(
        [python, "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        text=True,
    ).strip()
    paths = [*site.getsitepackages(), str(Path(__file__).resolve().parent)]
    hook = f"import plugin_call_counts; plugin_call_counts.install({str(work)!r})"
    (Path(purelib) / "counts.pth").write_text("\n".join([*paths, hook, ""]))
    subprocess.run([python, script, *args], check=True)


def install(folder):
    global active_directory
    if active_directory is not None:
        return
    active_directory = Path(folder)
    marker = active_directory / "phase"
    output = active_directory / "counts"

    def record(event):
        try:
            phase = marker.read_text()
        except FileNotFoundError:
            return
        if phase:
            with output.open("a") as stream:
                stream.write(f"{phase} {event}\n")

    original = sqlite3.connect

    def connect(*args, **kwargs):
        db = original(*args, **kwargs)
        db.set_trace_callback(
            lambda sql: record("sql." + sql.lstrip().split(maxsplit=1)[0].upper())
        )
        return db

    sqlite3.connect = sqlite3.dbapi2.connect = connect

    def enter(code, offset):
        if code.co_name == "send" and code.co_filename.endswith("/app/plugins/worker.py"):
            record("rpc." + sys._getframe(1).f_locals["frame"].get("method", "reply"))
            return None
        return sys.monitoring.DISABLE

    monitor = sys.monitoring
    monitor.use_tool_id(4, "plugin qualification")
    monitor.register_callback(4, monitor.events.PY_START, enter)
    monitor.set_events(4, monitor.events.PY_START)


@contextmanager
def sample(folder, phase):
    if folder is None:
        yield
        return
    marker = folder / "phase"
    marker.write_text(phase)
    try:
        yield
    finally:
        marker.unlink()


def verify(folder, calls):
    counts = Counter((folder / "counts").read_text().splitlines())
    print(json.dumps(dict(sorted(counts.items()))))
    assert counts["control sql.INSERT"] >= 1, "SQLite write control was invisible"
    for i in range(calls):
        label = f"plain-{i} "
        assert counts[label + "sql.SELECT"] > 0
        # Fail closed on any other statement or private RPC in this window.
        assert all(k == label + "sql.SELECT" for k in counts if k.startswith(label)), label
        for method in ("initialize", "workflow.invoke", "shutdown"):
            assert counts[f"approved-{i} rpc.{method}"] == 1
