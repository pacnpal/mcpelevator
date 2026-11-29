"""Operator-approved catalog.source@1 contributions."""

import asyncio
import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal, TypeVar

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlmodel import Session

from app.api.schemas import CatalogDetail, CatalogList, CatalogVersions
from app.catalog.base import CatalogUpstreamError, clamp_limit
from app.config import get_settings
from app.db import repo
from app.db.models import RUNNERS
from app.plugins.blueprints import Name, Namespace, Version, WireModel
from app.plugins.mount import manifests
from app.plugins.recipes import pin_key

_RESPONSE_LIMIT = 1024 * 1024
_DEADLINE_S = 15
_Response = TypeVar("_Response", bound=BaseModel)


class Contribution(WireModel):
    id: Name
    point: Literal["catalog.source@1"]
    label: str = Field(min_length=1, max_length=100)
    endpoint: str = Field(max_length=2048)

    @field_validator("endpoint")
    @classmethod
    def valid_endpoint(cls, value: str) -> str:
        try:
            url = httpx.URL(value)
        except httpx.InvalidURL as exc:
            raise ValueError("Invalid catalog endpoint") from exc
        if (
            not url.host
            or url.userinfo
            or url.query
            or url.fragment
            or not (
                url.scheme == "https"
                or (url.scheme == "http" and url.host in {"127.0.0.1", "::1"})
            )
        ):
            raise ValueError("Catalog endpoint must be HTTPS or literal HTTP loopback")
        return str(url)


class Manifest(WireModel):
    manifestVersion: Literal[1]
    hostApi: Literal["^1.0.0"]
    id: Namespace
    name: Name
    version: Version
    requests: list[Literal["catalog.read"]] = Field(min_length=1, max_length=1)
    contributes: list[Contribution] = Field(min_length=1, max_length=1)


@dataclass(frozen=True)
class CatalogPackage:
    manifest: Manifest
    digest: str

    @property
    def contribution(self) -> Contribution:
        return self.manifest.contributes[0]

    @property
    def id(self) -> str:
        return f"{self.manifest.id}/{self.contribution.id}"

    @property
    def label(self) -> str:
        return self.contribution.label

    install_support: Literal["auto"] = "auto"
    attribution_url = None

    @property
    def pin(self) -> dict:
        return {"digest": self.digest, "grants": self.manifest.requests}

    @property
    def pin_key(self) -> str:
        return pin_key(self.manifest.id, self.manifest.name)

    def approved(self, session: Session) -> bool:
        return repo.setting_get(session, self.pin_key) == self.pin

    def validate_activation(self, installed: list["CatalogPackage"], session: Session) -> None:
        if any(
            other.id == self.id and other.pin_key != self.pin_key and other.approved(session)
            for other in installed
        ):
            raise HTTPException(409, f"Duplicate catalog source: {self.id}")

    def review(self, session: Session) -> dict:
        return {
            "namespace": self.manifest.id,
            "name": self.manifest.name,
            "version": self.manifest.version,
            **self.pin,
            "enabled": self.approved(session),
        }

    def _token(self) -> str:
        # A replacement digest must receive its own binding before it can use a token.
        path = (
            get_settings().data_dir / "plugin-bindings" / self.manifest.id
            / self.manifest.name / self.contribution.id / f"{self.digest}.token"
        )
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
                raise OSError
            with path.open("rb") as stream:
                raw = stream.read(4097)
            if len(raw) <= 4096 and re.fullmatch(rb"[-A-Za-z0-9._~+/]+=*", raw.strip()):
                return raw.strip().decode("ascii")
        except OSError:
            pass
        raise CatalogUpstreamError("credential binding unavailable")

    async def _fetch(self, schema: type[_Response], **params: str | int | None) -> _Response:
        token = self._token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        }
        try:
            async with (
                asyncio.timeout(_DEADLINE_S),
                httpx.AsyncClient(trust_env=False, timeout=None) as http,
            ):
                async with http.stream(
                    "GET",
                    self.contribution.endpoint,
                    params={key: value for key, value in params.items() if value is not None},
                    headers=headers,
                    follow_redirects=False,
                ) as response:
                    response.raise_for_status()
                    if response.headers.get("content-encoding", "identity") != "identity":
                        raise CatalogUpstreamError("unsupported response encoding")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > _RESPONSE_LIMIT:
                            raise CatalogUpstreamError("response too large")
                        body.extend(chunk)
            result = schema.model_validate_json(body, strict=True, extra="forbid")
            if token in result.model_dump_json():
                raise CatalogUpstreamError("invalid response")
            return result
        except TimeoutError:
            raise CatalogUpstreamError("discovery deadline exceeded") from None
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise
            raise CatalogUpstreamError("upstream request failed") from None
        except httpx.HTTPError:
            raise CatalogUpstreamError("upstream request failed") from None
        except ValidationError:
            raise CatalogUpstreamError("invalid response") from None

    async def list_servers(
        self, http: httpx.AsyncClient, *, search: str | None, cursor: str | None, limit: int | None
    ) -> dict:
        page_size = clamp_limit(limit)
        result = await self._fetch(
            CatalogList, action="list", search=search, cursor=cursor, limit=page_size
        )
        if (
            result.source != self.id
            or len(result.servers) > page_size
            or len({row.id for row in result.servers}) != len(result.servers)
            or any(row.source != self.id for row in result.servers)
        ):
            raise CatalogUpstreamError("invalid response")
        return result.model_dump()

    async def list_versions(self, http: httpx.AsyncClient, *, id: str) -> list[str]:
        result = await self._fetch(CatalogVersions, action="versions", id=id)
        if len(set(result.versions)) != len(result.versions):
            raise CatalogUpstreamError("invalid response")
        return result.versions

    async def get_detail(self, http: httpx.AsyncClient, *, id: str, version: str) -> dict:
        result = await self._fetch(CatalogDetail, action="detail", id=id, version=version)
        if (
            result.source != self.id
            or (version != "latest" and result.server.version != version)
            or any(
                draft.installable and (draft.runner not in RUNNERS or not draft.command.strip())
                for draft in result.drafts
            )
        ):
            raise CatalogUpstreamError("invalid response")
        return result.model_dump()


def packages(*, inventory=False) -> list[CatalogPackage]:
    found = []
    for path in manifests(inventory=inventory):
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open("rb") as stream:
                data = stream.read(16_385)
            if len(data) > 16_384:
                continue
            manifest = Manifest.model_validate_json(data)
        except (OSError, ValidationError):
            continue
        if (manifest.id, manifest.name) == (path.parent.name, path.stem):
            found.append(CatalogPackage(manifest, hashlib.sha256(data).hexdigest()))
    return found


def approved_sources(session: Session) -> list[CatalogPackage]:
    approved = [item for item in packages() if item.approved(session)]
    counts = Counter(item.id for item in approved)
    return [item for item in approved if counts[item.id] == 1]
