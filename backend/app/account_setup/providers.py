"""Typed setup providers from the same digest-approved operator plugin mount."""

import hashlib
import re
from dataclasses import dataclass

from app.config import get_settings
from app.db import repo
from app.plugins.recipes import pin_key
from pydantic import TypeAdapter, ValidationError
from sdk.mcpe_recipe.setup import SetupProvider

_contract = TypeAdapter(SetupProvider)


@dataclass(frozen=True)
class InstalledProvider:
    provider: SetupProvider
    digest: str

    @property
    def pin_key(self):
        return pin_key(self.provider.namespace, self.provider.name)

    @property
    def pin(self):
        return {"digest": self.digest, "grants": ["setup.execute"]}

    def review(self, session):
        provider = self.provider
        return {
            "namespace": provider.namespace,
            "name": provider.name,
            "version": provider.version,
            **self.pin,
            "enabled": repo.setting_get(session, self.pin_key) == self.pin,
        }


def providers():
    found = []
    for path in sorted((get_settings().data_dir / "plugins").glob("*/*.json")):
        if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
            continue
        try:
            with path.open("rb") as stream:
                data = stream.read(16_385)
            if len(data) > 16_384:
                continue
            item = _contract.validate_json(data, strict=True, extra="forbid")
        except (OSError, ValidationError):
            continue
        if (
            (item.namespace, item.name) == (path.parent.name, path.stem)
            and re.fullmatch("[0-9a-f]{40}", item.repo_ref)
            and re.fullmatch("[A-Z][A-Z0-9_]*_PROFILE", item.profile_env)
            and (
                item.vault_env is None
                or re.fullmatch("[A-Z][A-Z0-9_]*_STORAGE", item.vault_env)
            )
            and all(
                argv and all(arg and "\x00" not in arg for arg in argv)
                for argv in (item.runtime, item.login, item.verify, item.logout)
            )
        ):
            found.append(InstalledProvider(item, hashlib.sha256(data).hexdigest()))
    return found


def approved_provider(session, server):
    matches = []
    for item in providers():
        p = item.provider
        if (
            server.runner == p.runner
            and server.repo_url == p.repo_url
            and server.repo_ref == p.repo_ref
            and [server.command, *(server.args or [])] == p.runtime
            and server.post_clone_script == p.build
            and not server.cwd
            and not server.setup_script
            and item.review(session)["enabled"]
        ):
            matches.append(item)
    return matches[0] if len(matches) == 1 else None
