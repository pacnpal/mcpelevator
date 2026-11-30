"""Compare the MCP contracts captured by saved verification cases."""

from __future__ import annotations

import hmac
import json
import secrets
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal

from mcp import types
from pydantic import BaseModel, JsonValue

from app.util import hash_token, secret_file

BASELINE_TTL_S = 24 * 60 * 60


class Provenance(BaseModel):
    route: str
    observed_at: float
    config_revision: str
    activation_started_at: datetime | None
    contract_revision: str = ""


class ContractChange(BaseModel):
    field: str
    source: Literal["tools/list", "tool_overrides", "group_hub"] = "tools/list"
    before: JsonValue = None
    after: JsonValue = None


class CaseComparison(BaseModel):
    status: Literal["unchanged", "rerun", "unknown"]
    upstream_name: str
    reason: Literal[
        "no_baseline", "expired_baseline", "route_changed", "caller_changed", "incomplete_discovery",
        "group_exposure_unavailable",
    ] | None = None
    baseline: Provenance | None = None
    current: Provenance | None = None
    saved_name_available: bool | None = None
    changes: list[ContractChange] = []


def document(tool: types.Tool) -> dict:
    return tool.model_dump(mode="json", by_alias=True, exclude_none=True)


def canonical(value: JsonValue) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def revision(contract: dict) -> str:
    return hash_token(canonical(contract))


def is_fresh(provenance: dict, now: float) -> bool:
    return 0 <= now - provenance["observed_at"] < BASELINE_TTL_S


@lru_cache(maxsize=4)
def _scope_key(data_dir: Path) -> bytes:
    return secret_file(data_dir / "verification.salt", lambda: secrets.token_bytes(32), lambda key: len(key) == 32)


def scope_fingerprint(data_dir: Path, scope: dict) -> str:
    # Scope includes authentication context. Persist only the keyed digest and
    # keep the installation key outside the DB.
    return hmac.digest(_scope_key(data_dir), canonical(scope).encode(), "sha256").hex()


def snapshot(
    tool: types.Tool | None, upstream_name: str, listed_names: set[str], overrides: dict,
    slug: str, groups: list[str] | None,
) -> dict:
    override = overrides.get(upstream_name) or {}
    return {
        "tool": document(tool) if tool is not None else None,
        "availability": "exposed" if tool is not None else "absent_from_observed_route",
        "override": override,
        "override_status": (
            None if not override else "upstream_not_observed" if tool is None
            else "name_not_applied" if override.get("name") not in (None, tool.name)
            else "applied"
        ),
        # Aliases are callable but never listed. An actual listed name wins.
        "aliases": sorted(set(override.get("aliases") or ()) - listed_names) if tool else [],
        "group_exposure": (
            {f"/g/{name}/mcp": f"{slug}_{tool.name}" for name in groups if tool is not None}
            if groups is not None else None
        ),
    }


def compare(before: dict, after: dict, upstream_name: str, saved_name: str) -> CaseComparison:
    old_tool, new_tool = before["tool"], after["tool"]
    changes = [
        ContractChange(field=field, before=old_tool.get(field), after=new_tool.get(field))
        for field in sorted(old_tool.keys() | new_tool.keys())
        if canonical(old_tool.get(field)) != canonical(new_tool.get(field))
    ] if old_tool is not None and new_tool is not None else []
    if before["availability"] != after["availability"]:
        changes.append(ContractChange(
            field="availability", before=before["availability"], after=after["availability"],
        ))
    changes.extend(
        ContractChange(field=field, source="tool_overrides", before=before[field], after=after[field])
        for field in ("aliases", "override", "override_status") if before[field] != after[field]
    )
    old_groups, new_groups = before["group_exposure"], after["group_exposure"]
    group_exposure_unavailable = (old_groups is None) != (new_groups is None)
    if old_groups is not None and new_groups is not None and old_groups != new_groups:
        changes.append(ContractChange(
            field="group_exposure", source="group_hub", before=old_groups, after=new_groups,
        ))
    return CaseComparison(
        status="rerun" if changes else "unknown" if group_exposure_unavailable else "unchanged",
        upstream_name=upstream_name,
        reason="group_exposure_unavailable" if group_exposure_unavailable else None,
        saved_name_available=new_tool is not None and (
            saved_name == new_tool["name"] or saved_name in after["aliases"]
        ),
        changes=changes,
    )
