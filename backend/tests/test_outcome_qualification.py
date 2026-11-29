"""Qualification commands observed through a disposable gateway's direct MCP and Usage APIs."""

import json
import os
import subprocess
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parents[2] / "scripts" / "bench-direct-outcomes.py"


def benchmark(*args):
    output = subprocess.check_output(
        [sys.executable, str(BENCH), *args],
        cwd=BENCH.parents[1] / "backend",
        env={**os.environ, "PYTHONPATH": ".:tests"},
        text=True, timeout=90,
    )
    return json.loads(output.strip().splitlines()[-1])


def test_retention_sweeps_a_known_hour_between_stream_chunks():
    assert benchmark("--retention") == {
        "seed_confirmed": 1, "hours_after_rewind": 0, "stream_chunks": 2, "stream_confirmed": 1,
    }


def test_observer_pair_reports_loss_and_measures_discovery_separately():
    for mode, confirmed in (("off", 0), ("on", 100)):
        result = benchmark("--observer", mode)
        assert result["observer"] == mode
        assert result["coverage"] == {"served": 100, "confirmed": confirmed, "dropped": 0}
        assert result["discovery_n"] == 100
        assert result["discovery_p95_ms"] > 0
        assert result["end_p95_ms"] >= result["first_body_p95_ms"] > 0
        assert result["traced_peak_KiB"] > 0


def test_held_export_reports_every_attempt_even_when_the_queue_fills():
    result = benchmark("--observer", "on", "--pressure")
    assert result["reported_attempts"] == 300
    assert result["coverage"] == {"served": 300, "confirmed": 256, "dropped": 44}
