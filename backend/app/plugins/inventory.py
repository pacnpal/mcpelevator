"""Common approval checks for mounted packages and verified release candidates."""

from app.account_setup.providers import providers
from app.auth.principal import admin_now
from app.catalog.contributed import CatalogPackage
from app.catalog.contributed import packages as catalog_packages
from app.db import repo
from app.plugins.blueprints import Installed, packages, validate_activation
from app.plugins.recipes import discover
from app.plugins.tool_policy import PolicyPackage
from fastapi import HTTPException


def installed(session):
    options = {"inventory": True, "session": session}
    return [
        *discover(**options),
        *packages(**options),
        *catalog_packages(**options),
        *providers(**options),
        *packages(PolicyPackage, **options),
    ]


def check_approval(bundle, peers, pin, session):
    if pin.digest != bundle.digest or sorted(pin.grants) != sorted(
        bundle.pin["grants"]
    ):
        raise HTTPException(
            409, "Package or grants changed. Review the current inventory."
        )
    if isinstance(bundle, Installed):
        validate_activation(
            bundle,
            [
                p
                for p in peers
                if isinstance(p, Installed) and type(p.package) is type(bundle.package)
            ],
            session,
        )
    if isinstance(bundle, CatalogPackage):
        bundle.validate_activation(
            [p for p in peers if isinstance(p, CatalogPackage)], session
        )


def save(session, principal, changes):
    def guard(s):
        if not admin_now(s, principal):
            raise HTTPException(403, "Admin role required")

    repo.setting_set_many(session, changes, guard=guard)
