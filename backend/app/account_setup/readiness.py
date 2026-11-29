"""Passive build evidence for a setup-backed Server's direct connection report."""

from app.auth.policy import can_use_runner
from app.auth.principal import refresh

from .providers import approved_provider
from .runtime import Desktop


def add_readiness(report, session, server, principal):
    if (
        server.runner != "command"
        or not server.repo_url
        or server.config_hash != report["configuration_fingerprint"]
    ):
        return
    item = approved_provider(session, server)
    if item is None:
        return
    try:
        desktop = Desktop.for_server(server)
        profile_matches = desktop.profile_matches(server, item.provider)
        built = desktop.root.is_dir() and desktop.built(server, item.provider)
    except (OSError, ValueError):
        built = profile_matches = False
    report["readiness"] = {
        "build": "built" if built else "build-required",
        "account": "unchecked",
    }
    caller = refresh(session, principal)
    report["can_verify_account"] = bool(
        built
        and profile_matches
        and item.provider.storage != "memory"
        and caller
        and server.owner_id is not None
        and caller.user_id == server.owner_id
        and can_use_runner(caller, server.runner)
    )
