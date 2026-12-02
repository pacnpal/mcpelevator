from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import wait_for_unit
from fastmcp import Client

from app.bridge.host import UPSTREAM_META_KEY
from app.db.models import Server
from app.supervisor.unit import ServerUnit, _AttemptFailed, tool_summary


FIXTURE = Path(__file__).with_name("stdio_server_fixture.py")


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def _wait_for(predicate, *, timeout: float = 8) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


def _settings(tmp_path: Path, **overrides):
    values = {
        "bridge_host": "127.0.0.1",
        "backend_root": Path(__file__).parents[1],
        "data_dir": tmp_path,
        "start_timeout_s": 3.0,
        "restart_budget": 2,
        "restart_stable_s": 0.1,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _server(tmp_path: Path, *, setup_script: str) -> Server:
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return Server(
        id="unit-test",
        slug="unit-test",
        name="Unit test",
        runner="command",
        command=sys.executable,
        args=[str(FIXTURE)],
        env={"EXPECTED_CWD": str(work)},
        cwd=str(work),
        setup_script=setup_script,
        config_hash="hash",
    )


def test_env_scrub_keeps_control_plane_secrets_from_children(tmp_path, monkeypatch):
    # The break-glass admin token must not reach an untrusted local-exec child — not in its own
    # env, and not recoverable from the (trusted) bridge parent's env via /proc/<ppid>/environ.
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(unit_module, "get_settings", lambda: _settings(tmp_path))
    monkeypatch.setenv("MCPE_ADMIN_TOKEN", "secret")
    monkeypatch.setenv("MCPE_PUBLIC_BASE_URL", "http://x")  # non-secret MCPE_ config
    monkeypatch.setenv("PATH", "/usr/bin")
    unit = ServerUnit(_server(tmp_path, setup_script="true"))
    unit.port = 12345

    bridge_env = unit._bridge_env(unit._bridge_payload())
    assert "MCPE_ADMIN_TOKEN" not in bridge_env               # secret kept out of the bridge parent
    assert bridge_env["MCPE_PUBLIC_BASE_URL"] == "http://x"   # non-secret config still available
    assert bridge_env["PATH"] == "/usr/bin"

    # The setup script gets the full child scrub: ALL of the elevator's MCPE_ namespace removed,
    # while the server's own vars and ordinary tooling env survive.
    setup_env = unit._effective_child_env()
    assert "MCPE_ADMIN_TOKEN" not in setup_env
    assert "MCPE_PUBLIC_BASE_URL" not in setup_env            # a child needs no elevator config
    assert setup_env["EXPECTED_CWD"] == str(tmp_path / "work")  # server var kept
    assert setup_env["PATH"] == "/usr/bin"


def test_env_scrub_drops_the_oidc_client_secret(tmp_path, monkeypatch):
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(unit_module, "get_settings", lambda: _settings(tmp_path))
    monkeypatch.setenv("MCPE_OIDC_CLIENT_SECRET", "secret")
    unit = ServerUnit(_server(tmp_path, setup_script="true"))
    unit.port = 12345
    assert "MCPE_OIDC_CLIENT_SECRET" not in unit._bridge_env(unit._bridge_payload())
    assert "MCPE_OIDC_CLIENT_SECRET" not in unit._effective_child_env()


async def test_setup_runs_before_bridge_with_child_environment_and_cwd(tmp_path, monkeypatch):
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(
        unit_module,
        "get_settings",
        lambda: _settings(tmp_path, start_timeout_s=60),
    )
    server = _server(
        tmp_path,
        setup_script=(
            "printf '%s|%s\\n' \"$EXPECTED_CWD\" \"$PWD\" > setup-env\n"
            "printf 'setup stdout\\n'\n"
            "printf 'setup stderr\\n' >&2\n"
            "touch setup-complete\n"
            "export SETUP_ONLY=must-not-leak\n"
            "cd /\n"
        ),
    )
    unit = ServerUnit(server)

    await unit.start(_port())
    try:
        await _wait_for(lambda: unit.state in {"running", "failed"})
        assert unit.state == "running", "\n".join(unit.logs.snapshot())
        work = Path(server.cwd or "")
        assert (work / "setup-env").read_text().strip() == f"{work}|{work}"
        logs = unit.logs.snapshot()
        assert any("attempt 1/2: setup" in line for line in logs)
        assert "setup stdout" in logs
        assert "setup stderr" in logs
        assert any("attempt 1/2: bridge" in line for line in logs)
    finally:
        await unit.stop()


async def test_readiness_discovers_a_strict_dual_era_stdio_server(tmp_path, monkeypatch):
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(
        unit_module,
        "get_settings",
        lambda: _settings(tmp_path, restart_budget=1, start_timeout_s=60),
    )
    server = _server(tmp_path, setup_script="")
    server.args = [str(FIXTURE.with_name("strict_stdio_server_fixture.py")), "dual-era"]
    unit = ServerUnit(server)
    await unit.start(_port())
    try:
        await wait_for_unit(unit, lambda: unit.state == "running")
        assert [tool["name"] for tool in unit.tools] == ["ping"]
        async with Client(f"http://{unit.host}:{unit.port}/mcp") as caller:
            assert [tool.name for tool in await caller.list_tools()] == ["ping"]
            assert (await caller.call_tool("ping", {})).content[0].text == "pong"
    finally:
        await unit.stop()


async def test_setup_failure_retries_then_becomes_terminal(tmp_path, monkeypatch):
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(unit_module, "get_settings", lambda: _settings(tmp_path))
    server = _server(
        tmp_path,
        setup_script=(
            "n=0; [ ! -f attempts ] || n=$(cat attempts)\n"
            "n=$((n + 1)); printf '%s\\n' \"$n\" > attempts\n"
            "printf 'setup failed\\n'\n"
            "exit 7\n"
        ),
    )
    released: list[int] = []
    unit = ServerUnit(server, release_port=released.append)

    port = _port()
    await unit.start(port)
    await _wait_for(
        lambda: unit.startup_status is not None
        and unit.startup_status.phase == "retry_wait"
    )
    assert unit.startup_status is not None
    assert unit.startup_status.next_retry_at is not None
    retry_delay = (
        unit.startup_status.next_retry_at - datetime.now(timezone.utc)
    ).total_seconds()
    assert 1.5 <= retry_delay <= 2.1
    await _wait_for(lambda: unit.state == "failed")

    assert (Path(server.cwd or "") / "attempts").read_text().strip() == "2"
    assert "setup exited with code 7" in (unit.last_error or "")
    logs = unit.logs.snapshot()
    assert sum("setup failed" in line for line in logs) == 2
    assert not any("starting bridge" in line for line in logs)
    assert released == [port]
    assert unit.port is None
    await unit.stop()
    assert released == [port]


async def test_terminal_failure_with_known_signature_carries_a_hint(tmp_path, monkeypatch):
    # A child that dies with the mcp 2.x import break leaves its traceback in the
    # activation logs; the terminal last_error must carry the actionable hint —
    # and a SETUP-phase failure must get the setup-side remedy (its shell is
    # beyond any launch-argv pin), not a runner-argv one.
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(
        unit_module, "get_settings", lambda: _settings(tmp_path, restart_budget=1)
    )
    server = _server(
        tmp_path,
        setup_script=(
            "printf \"ImportError: cannot import name 'McpError' "
            "from 'mcp.shared.exceptions'\\n\"\n"
            "exit 1\n"
        ),
    )
    unit = ServerUnit(server)

    await unit.start(_port())
    await _wait_for(lambda: unit.state == "failed")

    assert "setup exited with code 1" in (unit.last_error or "")
    assert "(hint:" in (unit.last_error or "")
    assert "setup script" in (unit.last_error or "")
    await unit.stop()


async def test_setup_timeout_prevents_bridge_launch(tmp_path, monkeypatch):
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(
        unit_module,
        "get_settings",
        lambda: _settings(tmp_path, start_timeout_s=0.1, restart_budget=1),
    )
    unit = ServerUnit(_server(tmp_path, setup_script="sleep 60"))

    await unit.start(_port())
    await _wait_for(lambda: unit.state == "failed", timeout=3)

    assert "setup timed out after 0.1s" in (unit.last_error or "")
    assert not any("starting bridge" in line for line in unit.logs.snapshot())
    await unit.stop()


async def test_setup_timeout_kills_background_child_holding_logs_open(tmp_path, monkeypatch):
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(
        unit_module,
        "get_settings",
        lambda: _settings(tmp_path, start_timeout_s=0.1, restart_budget=1),
    )
    server = _server(
        tmp_path,
        setup_script=(
            "sh -c 'trap \"\" TERM; while :; do sleep 1; done' & "
            "echo $! > child-pid"
        ),
    )
    unit = ServerUnit(server)
    pid_file = Path(server.cwd or "") / "child-pid"

    await unit.start(_port())
    await _wait_for(lambda: unit.state == "failed", timeout=3)
    child_pid = int(pid_file.read_text())

    def child_is_gone() -> bool:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            return True
        return False

    await _wait_for(child_is_gone, timeout=3)
    assert "setup timed out after 0.1s" in (unit.last_error or "")
    assert not any("starting bridge" in line for line in unit.logs.snapshot())
    await unit.stop()


async def test_stop_during_setup_kills_the_process_group(tmp_path, monkeypatch):
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(
        unit_module,
        "get_settings",
        lambda: _settings(tmp_path, start_timeout_s=60, restart_budget=1),
    )
    server = _server(
        tmp_path,
        setup_script="sleep 60 & echo $! > child-pid; wait",
    )
    unit = ServerUnit(server)
    pid_file = Path(server.cwd or "") / "child-pid"

    await unit.start(_port())
    await _wait_for(pid_file.exists)
    child_pid = int(pid_file.read_text())
    await unit.stop()

    def child_is_gone() -> bool:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            return True
        return False

    await _wait_for(child_is_gone, timeout=3)
    assert unit.state == "stopped"
    assert unit.startup_status is None


async def test_stop_cancels_readiness_probe(tmp_path, monkeypatch):
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(
        unit_module,
        "get_settings",
        lambda: _settings(tmp_path, start_timeout_s=60, restart_budget=1),
    )
    unit = ServerUnit(_server(tmp_path, setup_script="touch setup-complete"))
    probe_started = asyncio.Event()
    probe_cancelled = asyncio.Event()

    async def blocked_probe(url: str, timeout: float):
        probe_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            probe_cancelled.set()

    monkeypatch.setattr(unit, "_probe", blocked_probe)
    await unit.start(_port())
    await asyncio.wait_for(probe_started.wait(), timeout=3)
    await asyncio.wait_for(unit.stop(), timeout=3)

    assert probe_cancelled.is_set()
    assert unit.state == "stopped"


async def test_exit_after_stable_run_waits_before_fresh_activation(tmp_path, monkeypatch):
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(
        unit_module,
        "get_settings",
        lambda: _settings(
            tmp_path, start_timeout_s=60, restart_budget=1, restart_stable_s=0.05
        ),
    )
    server = _server(tmp_path, setup_script="touch setup-complete")
    unit = ServerUnit(server)

    await unit.start(_port())
    try:
        await wait_for_unit(unit, lambda: unit.state == "running")
        await asyncio.sleep(0.1)
        assert unit.proc is not None
        os.killpg(unit.proc.pid, 15)

        await wait_for_unit(
            unit,
            lambda: unit.startup_status is not None
            and unit.startup_status.phase == "retry_wait"
        )
        assert unit.state == "starting"
        assert unit.last_error is None
        await wait_for_unit(unit, lambda: unit.state == "unhealthy")
        assert "bridge exited" in (unit.last_error or "")
    finally:
        await unit.stop()


def test_per_tool_policy_reaches_the_bridge_payload(tmp_path):
    """The one seam nothing else covers: a Server row's per-tool policy has to survive
    `build_spec` -> ProcessSpec -> the JSON the bridge process actually reads. Every hop
    is a plain copy, so a drop anywhere would leave the registry AND bridge tests green
    while hiding and renaming silently did nothing in production."""
    server = _server(tmp_path, setup_script="")
    server.disabled_tools = ["secret"]
    server.tool_overrides = {"do_thing": {"name": "run_report", "description": "Runs it."}}

    payload = ServerUnit(server)._bridge_payload()

    assert payload["disabled_tools"] == ["secret"]
    assert payload["tool_overrides"] == {
        "do_thing": {"name": "run_report", "description": "Runs it."}
    }
    # The payload is handed to the bridge as JSON — it must round-trip as-is.
    assert json.loads(json.dumps(payload))["tool_overrides"] == payload["tool_overrides"]


def test_normalize_schema_dialect_omitted_from_payload_when_off(tmp_path):
    """Unlike every other bridge-payload field, `normalize_schema_dialect` is OMITTED
    (not sent as `False`) when unset — review on #124: always including it would grow
    every already-persisted spec on the next reconcile, and a spec accepted right up
    against BRIDGE_SPEC_MAX_BYTES before this field existed could cross the limit on
    upgrade alone (the startup hash backfill doesn't re-run the launchability check).
    `_tool_transform` already reads a missing key as falsy, so this must be a no-op."""
    server = _server(tmp_path, setup_script="")
    assert "normalize_schema_dialect" not in ServerUnit(server)._bridge_payload()

    server.normalize_schema_dialect = True
    assert ServerUnit(server)._bridge_payload()["normalize_schema_dialect"] is True


def test_serialize_client_requests_lands_in_payload_only_when_on(tmp_path):
    """Like `normalize_schema_dialect`, a NEW payload key: omitted when off so upgrading
    never grows an already-persisted spec, and the bridge reads it missing as off."""
    server = _server(tmp_path, setup_script="")
    assert "serialize_client_requests" not in ServerUnit(server)._bridge_payload()

    server.serialize_client_requests = True
    assert ServerUnit(server)._bridge_payload()["serialize_client_requests"] is True


def test_attach_stderr_on_error_lands_in_payload_only_when_on(tmp_path):
    """Same rule as `serialize_client_requests`: a new key, present only when on."""
    server = _server(tmp_path, setup_script="")
    server.serialize_client_requests = True
    assert "attach_stderr_on_error" not in ServerUnit(server)._bridge_payload()

    server.attach_stderr_on_error = True
    assert ServerUnit(server)._bridge_payload()["attach_stderr_on_error"] is True


def test_tool_summary_lifts_the_upstream_name_out_of_meta():
    """A renamed tool's cached entry carries `upstream_name` so the UI has a stable
    identity for it; an un-renamed tool carries none (its `name` IS the upstream name)."""
    renamed = SimpleNamespace(
        name="run_report",
        description="Runs it.",
        input_schema={},
        output_schema=None,
        meta={UPSTREAM_META_KEY: {"name": "do_thing"}},
    )
    plain = SimpleNamespace(
        name="echo", description="", input_schema={}, output_schema=None, meta=None
    )

    assert tool_summary(renamed)["upstream_name"] == "do_thing"
    assert "upstream_name" not in tool_summary(plain)
    # A malformed marker (a foreign server setting the same key) is ignored, not trusted.
    bogus = SimpleNamespace(
        name="x", description="", input_schema={}, output_schema=None,
        meta={UPSTREAM_META_KEY: "not-an-object"},
    )
    assert "upstream_name" not in tool_summary(bogus)


def test_oversized_launch_spec_fails_legibly(tmp_path):
    """The spec goes to the bridge in one environment variable, and Linux caps a single
    exec string at 128 KiB. Without this check the activation dies on an opaque E2BIG and
    retries itself offline; the operator gets a message naming the cause instead. Covers
    every contributor to the payload, including the ones with no cap of their own."""
    server = _server(tmp_path, setup_script="")
    server.env = {"HUGE": "x" * (129 * 1024)}  # no per-field cap of its own
    unit = ServerUnit(server)
    unit.port = 12345

    # An oversized spec must not reach create_subprocess_exec.
    with pytest.raises(_AttemptFailed, match="too large"):
        unit._bridge_env(unit._bridge_payload())


async def test_failing_attempt_sets_last_error_and_logs_why(tmp_path, monkeypatch, caplog):
    # A server retrying a broken setup must not read as clean: last_error carries the
    # attempt's failure during the retry wait, and the standard (non-debug) log says a
    # server failed and quotes its own output, so the reason is there without the UI.
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(unit_module, "get_settings", lambda: _settings(tmp_path))
    caplog.set_level("INFO", logger="app.supervisor.unit")
    unit = ServerUnit(
        _server(tmp_path, setup_script="printf 'E: something broke here\\n'\nexit 100\n")
    )

    await unit.start(_port())
    await _wait_for(
        lambda: unit.startup_status is not None and unit.startup_status.phase == "retry_wait"
    )
    assert unit.last_error == "attempt 1/2 failed: setup exited with code 100"
    await _wait_for(lambda: unit.state == "failed")
    await unit.stop()

    records = [(r.levelname, r.getMessage()) for r in caplog.records]
    assert ("INFO", "server unit-test: starting (runner command, up to 2 attempt(s), "
            "start timeout 3s)") in records
    assert any(
        level == "WARNING" and "attempt 1/2 failed: setup exited with code 100" in msg
        for level, msg in records
    )
    failed = [msg for level, msg in records if level == "ERROR"]
    assert len(failed) == 1
    assert failed[0].startswith(
        "server unit-test: failed to start after 2 attempt(s): setup exited with code 100"
    )
    assert "    E: something broke here" in failed[0]  # the server's own output, quoted
    assert ("INFO", "server unit-test: stopped") in records


async def test_running_clears_last_error_and_logs_ready(tmp_path, monkeypatch, caplog):
    # Fail once, then succeed: the first attempt's failure stays on last_error through
    # the retry wait and the next attempt, and clears only once the server runs.
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(
        unit_module, "get_settings", lambda: _settings(tmp_path, start_timeout_s=10.0)
    )
    caplog.set_level("INFO", logger="app.supervisor.unit")
    unit = ServerUnit(
        _server(tmp_path, setup_script="[ -f ok ] || { touch ok; exit 3; }\ntouch setup-complete\n")
    )
    try:
        await unit.start(_port())
        await _wait_for(
            lambda: unit.startup_status is not None
            and unit.startup_status.phase == "retry_wait"
        )
        assert unit.last_error == "attempt 1/2 failed: setup exited with code 3"
        await _wait_for(lambda: unit.state == "running", timeout=15)
        assert unit.last_error is None
        assert any(
            r.levelname == "INFO"
            and r.getMessage().startswith("server unit-test: running on port")
            for r in caplog.records
        )
    finally:
        await unit.stop()


async def test_per_server_start_timeout_overrides_the_default(tmp_path, monkeypatch):
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(
        unit_module,
        "get_settings",
        lambda: _settings(tmp_path, start_timeout_s=60.0, restart_budget=1),
    )
    server = _server(tmp_path, setup_script="sleep 60")
    server.start_timeout_s = 1
    unit = ServerUnit(server)

    await unit.start(_port())
    await _wait_for(lambda: unit.state == "failed", timeout=5)
    assert "setup timed out after 1s" in (unit.last_error or "")
    await unit.stop()


def _fake_dpkg_bin(tmp_path: Path, *, uid: str, audit: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "id").write_text(f"#!/bin/sh\necho {uid}\n")
    # The preamble's `ls -A /var/lib/dpkg/updates` must not see the host's own journal.
    (bin_dir / "ls").write_text("#!/bin/sh\n")
    (bin_dir / "dpkg").write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = --audit ]; then printf %s "{audit}"; exit 0; fi\n'
        'echo "dpkg called: $*" >> "$DPKG_CALLS"\n'
    )
    for tool in ("id", "dpkg", "ls"):
        (bin_dir / tool).chmod(0o755)
    return bin_dir


@pytest.mark.parametrize(
    ("uid", "audit", "repaired"),
    [
        ("0", "The following packages are only half configured", True),
        ("0", "", False),  # nothing interrupted: dpkg is left alone
        ("1000", "The following packages are only half configured", False),  # not root
    ],
)
def test_setup_preamble_repairs_an_interrupted_dpkg(tmp_path, uid, audit, repaired):
    # A setup stopped mid-apt (a disable, a restart, its own deadline) leaves dpkg
    # interrupted, and every later apt call then refuses. The preamble each setup runs
    # behind repairs exactly that case, as root, and nothing else.
    import subprocess

    from app.supervisor.unit import DPKG_REPAIR_PREAMBLE

    bin_dir = _fake_dpkg_bin(tmp_path, uid=uid, audit=audit)
    calls = tmp_path / "calls"
    result = subprocess.run(
        ["/bin/sh", "-e", "-c", DPKG_REPAIR_PREAMBLE + "echo setup ran"],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "DPKG_CALLS": str(calls)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip().endswith("setup ran")
    if repaired:
        assert calls.read_text() == "dpkg called: --configure -a\n"
        assert "dpkg was interrupted by an earlier run" in result.stdout
    else:
        assert not calls.exists()
        assert result.stdout.strip() == "setup ran"


async def test_failure_tail_hides_the_servers_secret_env_values(tmp_path, monkeypatch, caplog):
    # debug.scrub only recognizes labelled secrets; a child echoing a bare secret value
    # must not put it in the container log through the failure tail.
    from app import sealed
    from app.supervisor import unit as unit_module

    monkeypatch.setattr(
        unit_module, "get_settings", lambda: _settings(tmp_path, restart_budget=1)
    )
    caplog.set_level("INFO", logger="app.supervisor.unit")
    server = _server(tmp_path, setup_script='echo "upstream said: $UPSTREAM_KEY"\nexit 1\n')
    server.env = {**server.env, "UPSTREAM_KEY": sealed.seal("plain-secret-value-123")}
    unit = ServerUnit(server)

    await unit.start(_port())
    await _wait_for(lambda: unit.state == "failed")
    await unit.stop()

    failed = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert len(failed) == 1
    assert "upstream said: <hidden>" in failed[0]
    assert "plain-secret-value-123" not in failed[0]


async def test_a_port_taken_before_the_bridge_binds_never_fails_the_activation(
    tmp_path, monkeypatch
):
    # Issue #302: another process grabs the allocated port in the moment before the
    # bridge starts listening. The activation must still come up, on every attempt.
    from app.supervisor import unit as unit_module
    from app.supervisor.supervisor import Supervisor

    monkeypatch.setattr(
        unit_module, "get_settings", lambda: _settings(tmp_path, start_timeout_s=60)
    )
    squatters: list[socket.socket] = []
    launch = ServerUnit._launch_bridge

    async def launch_after_a_squatter(self, attempt, max_attempts):
        squatter = socket.socket()
        try:
            squatter.bind((self.host, self.port))
            squatter.listen()
            squatters.append(squatter)
        except OSError:
            squatter.close()
        await launch(self, attempt, max_attempts)

    monkeypatch.setattr(ServerUnit, "_launch_bridge", launch_after_a_squatter)
    server = _server(tmp_path, setup_script="touch setup-complete")
    sup = Supervisor()
    await sup._start(server)
    unit = sup.units[server.id]
    try:
        await wait_for_unit(unit, lambda: unit.state == "running")
        assert sup.endpoint(server.slug) == (unit.host, unit.port)
    finally:
        await unit.stop()
        for squatter in squatters:
            squatter.close()
