"""Public command contract for the connection diagnosis qualification."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

COMMAND = Path(__file__).resolve().parents[2] / "scripts" / "qualify-connection-diagnosis.py"


def run_qualification(*args, env=None, cwd=None):
    return json.loads(
        subprocess.check_output(
            [sys.executable, str(COMMAND), *args],
            env=env,
            cwd=cwd,
            text=True,
            timeout=90,
        )
    )


@pytest.fixture(scope="module")
def command_report():
    return run_qualification("--runner", "command")


def test_lists_each_required_runner_and_wire_revision():
    matrix = run_qualification("--list")
    assert matrix == {
        "runners": [
            "command",
            "npx",
            "uvx",
            "docker",
            "remote-http",
            "remote-sse",
            "openapi",
            "graphql",
        ],
        "direct_diagnosis": ["2026-07-28"],
        "group_diagnosis": ["2026-07-28", "2025-11-25"],
        "client_calls": ["2026-07-28", "2025-11-25"],
        "control_authority": ["admin", "owner", "other-member", "anonymous"],
        "official_conformance": {
            "commit": "96a6f9478b7f2e125cf0360a213383cf57533893",
            "requirements": ["2026-07-28", "2025-11-25"],
            "roles": ["server", "client"],
        },
    }


def test_missing_local_image_is_an_explicit_skip():
    report = run_qualification("--runner", "docker")
    assert report == {
        "samples": [],
        "skipped": [{"runner": "docker", "reason": "No local fixture image was supplied."}],
        "summary": {
            "runners_sampled": 0,
            "first_call": {"n": 0, "unknown": 0, "median_ms": None},
            "diagnosis": {"n": 0, "unknown": 0, "median_ms": None},
            "actionable_remedies": 0,
            "repeat_failures": 0,
            "failures_after_remedy": 0,
            "unknown_observations": 0,
        },
    }


def test_command_measures_a_success_and_two_seeded_configuration_failures(command_report):
    report = command_report
    (sample,) = report["samples"]
    assert sample["runner"] == "command"
    assert sample["first_calls"][0]["elapsed_ms"] > 0
    assert [check["reason"] for check in sample["failure_checks"]] == [
        "mcp_http_disabled",
        "mcp_http_disabled",
    ]
    assert all(check["actionable"] for check in sample["failure_checks"])
    assert report["summary"]["repeat_failures"] == 1
    assert sample["remediated"] is True


def test_command_pins_group_and_direct_client_eras(command_report):
    (sample,) = command_report["samples"]
    assert [(call["route"], call["revision"]) for call in sample["first_calls"]] == [
        ("direct", "2026-07-28"),
        ("direct", "2025-11-25"),
        ("group", "2026-07-28"),
        ("group", "2025-11-25"),
    ]
    assert sample["group_discovery"] == {"2026-07-28": "tools_listed", "2025-11-25": "tools_listed"}


def test_missing_launcher_is_reported_without_attempting_network():
    report = run_qualification("--runner", "npx", env={**os.environ, "PATH": ""})
    assert report["skipped"] == [{"runner": "npx", "reason": "npx is unavailable on PATH."}]


def test_remote_http_uses_an_independent_loopback_peer():
    (sample,) = run_qualification("--runner", "remote-http")["samples"]
    assert (sample["runner"], sample["upstream"]) == ("remote-http", "streamable-http")
    assert sample["first_calls"][0]["elapsed_ms"] > 0
    assert sample["remediated"] is True


def test_control_authority_and_group_refusal_are_measured(command_report):
    (sample,) = command_report["samples"]
    assert sample["visibility"] == {
        "admin": {"direct": 200, "group": 200},
        "owner": {"direct": 200, "group": 403},
        "other-member": {"direct": 404, "group": 404},
        "anonymous": {"direct": 401, "group": 401},
    }
    assert sample["protected_group"] == {
        "stage": "route",
        "status": "unknown",
        "reason": "client_authentication_untested",
    }


def test_openapi_translation_is_qualified_over_loopback():
    (sample,) = run_qualification("--runner", "openapi")["samples"]
    assert (sample["runner"], sample["upstream"]) == ("openapi", "REST")
    assert sample["first_calls"][0]["elapsed_ms"] > 0


def test_graphql_translation_is_qualified_over_loopback():
    (sample,) = run_qualification("--runner", "graphql")["samples"]
    assert (sample["runner"], sample["upstream"]) == ("graphql", "GraphQL")
    assert sample["first_calls"][0]["elapsed_ms"] > 0


def test_failed_activation_is_explained_by_the_control_mcp_snapshot(command_report):
    activation = command_report["samples"][0]["failed_activation"]
    assert activation["reason"] == "server_failed"
    assert activation["elapsed_ms"] > 0
    assert activation["authorized_log_reads"] == ["tool", "resource"]
    assert activation["other_member_log"] == "denied"
    assert activation["remediated"] is True


def test_qualification_ignores_the_invoking_directory_dotenv(tmp_path):
    (tmp_path / ".env").write_text("MCPE_RESTART_STABLE_S=not-a-number\n")
    result = run_qualification("--runner", "command", cwd=tmp_path)
    assert result["summary"]["runners_sampled"] == 1


def test_offline_remote_recovery_on_selected_direct_route():
    result = run_qualification("--offline-remote")
    assert result["route"] == "/s/offline-remote/mcp"
    assert result["failure"] == {
        "stage": "protocol", "status": "fail", "reason": "protocol_failed",
        "remedy": "Inspect the Server's activation log and upstream endpoint.",
    }
    assert result["recovered"] == {"discovery": "tools_listed", "reply": "pong"}


def test_cold_activation_measures_readiness_before_the_first_verified_call():
    for observer in ("off", "on"):
        sample = run_qualification("--activation-observer", observer)
        assert sample["observer"] == observer
        assert len(sample["activation_ms"]) == 3
        assert min(sample["activation_ms"]) > 0
        assert sample["verified_replies"] == ["pong"] * 3


@pytest.mark.skipif(not os.environ.get("MCP_REFEREE"), reason="requires installed pinned referee")
def test_referee_plan_separates_required_omissions_by_revision_and_role():
    driver = COMMAND.with_name("qualify-mcp-referee.py")
    plan = json.loads(subprocess.check_output(
        [sys.executable, str(driver), "--plan"], text=True, timeout=15,
    ))
    assert plan["referee"] == "96a6f9478b7f2e125cf0360a213383cf57533893"
    assert [len(plan["revisions"][rev][role]["required_unselected"])
            for rev in ("2025-11-25", "2026-07-28") for role in ("server", "client")] == [
                25, 16, 34, 30,
            ]
    legacy = plan["revisions"]["2025-11-25"]
    modern = plan["revisions"]["2026-07-28"]
    assert legacy["server"]["targets"]["ping"] == ["direct", "group"]
    for revision in (legacy, modern):
        assert revision["server"]["targets"]["tools-call-simple-text"] == ["direct"]
        assert revision["server"]["targets"]["tools-call-error"] == ["direct"]
    assert modern["client"]["targets"]["request-metadata"] == ["remote-bridge"]
    assert "server-stateless" in modern["server"]["required_unselected"]
