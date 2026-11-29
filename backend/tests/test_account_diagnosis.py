"""Readiness at the control API with an independently built setup provider."""

pytest_plugins = ("test_account_setup",)


def diagnosis(client, setup):
    return (
        client.post(setup.removesuffix("/account-setup") + "/diagnostics")
        .raise_for_status()
        .json()
    )


def test_unbuilt_provider_reports_build_separately_from_unchecked_account(
    client, desktop
):
    report = diagnosis(client, desktop)
    assert report.get("readiness") == {
        "build": "build-required",
        "account": "unchecked",
    }


def test_built_owner_can_verify_without_ordinary_diagnosis_running_the_cli(
    client, built, monkeypatch, tmp_path
):
    calls = tmp_path / "provider-actions"
    monkeypatch.setenv("FIXTURE_ACTION_LOG", str(calls))
    report = diagnosis(client, built)
    assert not calls.exists()
    assert report["readiness"] == {"build": "built", "account": "unchecked"}
    assert report.get("can_verify_account") is True
    assert client.post(built + "/verify").json()["state"] == "sign-in-required"
    assert calls.read_text().splitlines() == ["status --validate"]


def test_signed_out_running_server_passes_discovery_without_account_actions(
    client, built, monkeypatch, tmp_path
):
    import socket
    import time

    import pytest

    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 0))
        except PermissionError:
            pytest.skip("Gateway discovery requires host loopback")
    server = built.removesuffix("/account-setup")
    calls = tmp_path / "provider-actions"
    monkeypatch.setenv("FIXTURE_ACTION_LOG", str(calls))
    client.patch(server, json={"auth_provider": "none"}).raise_for_status()
    client.post(server + "/enable").raise_for_status()
    try:
        deadline = time.monotonic() + 45
        while (state := client.get(server).raise_for_status().json())[
            "state"
        ] != "running":
            assert time.monotonic() < deadline, state["state"]
            time.sleep(0.1)
        report = diagnosis(client, built)
        discovery = next(row for row in report["stages"] if row["stage"] == "discovery")
        assert discovery["reason"] == "tools_listed"
        assert report["readiness"] == {"build": "built", "account": "unchecked"}
        assert not calls.exists()
        assert client.post(built + "/verify").json()["state"] == "sign-in-required"
        assert calls.read_text().splitlines() == ["status --validate"]
    finally:
        client.post(server + "/disable").raise_for_status()


def test_verification_requires_current_authority_until_the_result_is_returned(
    client, desktop, tmp_path, monkeypatch
):
    import time
    from concurrent.futures import ThreadPoolExecutor

    from test_ownership import _reset, _setup

    marker = tmp_path / "verifying"
    monkeypatch.setenv("FIXTURE_VERIFY_MARKER", str(marker))
    server = desktop.removesuffix("/account-setup")
    try:
        admin, member, owner = _setup(client, local_runners=True)
        client.patch(server, headers=admin, json={"owner_id": owner}).raise_for_status()
        client.post(desktop + "/build", headers=member).raise_for_status()
        assert (
            client.post(server + "/diagnostics", headers=admin).json()[
                "can_verify_account"
            ]
            is False
        )
        assert client.post(desktop + "/verify", headers=admin).status_code == 403
        with ThreadPoolExecutor() as pool:
            verifying = pool.submit(client.post, desktop + "/verify", headers=member)
            try:
                deadline = time.monotonic() + 5
                while not marker.exists():
                    assert time.monotonic() < deadline, "Verification did not start"
                    time.sleep(0.02)
                client.patch(
                    f"/api/users/{owner}", headers=admin, json={"local_runners": False}
                ).raise_for_status()
            finally:
                marker.unlink(missing_ok=True)
            assert verifying.result().status_code == 403
    finally:
        _reset()


def test_unreadable_saved_session_is_storage_failure_and_can_be_verified_after_recovery(
    client, built, monkeypatch
):
    client.post(built + "/login").raise_for_status()
    monkeypatch.setenv(
        "FIXTURE_ERROR", "Stored Giftful session has an unsupported or invalid format."
    )
    response = client.post(built + "/verify").raise_for_status().json()
    assert response["state"] == "vault-unavailable"
    assert "PRIVATE-UPSTREAM-DATA" not in str(response)
    monkeypatch.delenv("FIXTURE_ERROR")
    assert client.post(built + "/verify").json() == {"state": "verified"}


def test_offline_verification_keeps_valid_session_even_when_transport_mentions_keychain(
    client, built, monkeypatch
):
    client.post(built + "/login").raise_for_status()
    monkeypatch.setenv(
        "FIXTURE_ERROR",
        "Unable to reach Giftful: getaddrinfo ENOTFOUND keychain.proxy.invalid",
    )
    assert client.post(built + "/verify").json() == {
        "state": "inconclusive",
        "remedy": "Check the upstream connection and verify again.",
    }
    monkeypatch.delenv("FIXTURE_ERROR")
    assert client.post(built + "/verify").json() == {"state": "verified"}
