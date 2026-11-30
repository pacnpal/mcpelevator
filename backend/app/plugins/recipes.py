"""Discover operator-mounted static recipe files. Approval pins the exact bytes read."""

import json
from dataclasses import dataclass

from app.db import repo
from app.plugins.mount import PIN_PREFIX, STATIC_LIMIT, load_packages
from sdk.mcpe_recipe import CONTRACT, unpack
from sqlmodel import Session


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


def parse_recipe(data, digest):
    return Bundle(unpack(json.loads(data)), digest)


def discover(*, inventory=False, session=None) -> list[Bundle]:
    return load_packages(parse_recipe, STATIC_LIMIT, inventory=inventory, session=session)
