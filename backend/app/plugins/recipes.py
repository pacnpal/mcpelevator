"""Discover operator-mounted static recipe files. Approval pins the exact bytes read."""

import hashlib
import json
from dataclasses import dataclass

from app.db import repo
from app.plugins.mount import manifests
from sdk.mcpe_recipe import CONTRACT, unpack
from sqlmodel import Session

PIN_PREFIX = "plugin.recipe:"


def pin_key(namespace: str, name: str) -> str:
    return f"{PIN_PREFIX}{namespace}/{name}"


@dataclass(frozen=True)
class Bundle:
    recipe: dict[str, str]
    digest: str

    @property
    def pin_key(self) -> str:
        return pin_key(self.recipe["namespace"], self.recipe["name"])

    @property
    def pin(self) -> dict:
        return {"digest": self.digest, "grants": CONTRACT["bundle"]["requests"]}

    def review(self, session: Session) -> dict:
        pin = self.pin
        return {
            "namespace": self.recipe["namespace"],
            "name": self.recipe["name"],
            "version": self.recipe["version"],
            **pin,
            "enabled": repo.setting_get(session, self.pin_key) == pin,
        }


def discover(*, inventory=False) -> list[Bundle]:
    bundles = []
    for path in manifests(inventory=inventory):
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open("rb") as stream:
                data = stream.read(16_385)
            if len(data) > 16_384:
                continue
            recipe = unpack(json.loads(data))
        except (OSError, ValueError, RecursionError):
            continue
        if (recipe["namespace"], recipe["name"]) == (path.parent.name, path.stem):
            bundles.append(Bundle(recipe, hashlib.sha256(data).hexdigest()))
    return bundles
