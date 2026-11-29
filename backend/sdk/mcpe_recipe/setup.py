"""Version 1 of the desktop account setup contribution."""

from dataclasses import dataclass
from typing import Literal


@dataclass
class SetupProvider:
    point: Literal["server.setup@1"]
    namespace: str
    name: str
    version: str
    runner: Literal["command"]
    repo_url: str
    repo_ref: str
    build: str
    runtime: list[str]
    login: list[str]
    verify: list[str]
    logout: list[str]
    profile_env: str
    storage: Literal["system-vault", "memory"]
    login_method: Literal["browser", "device-code"]
    terminal: list[str] | None = None
    vault_env: str | None = None
