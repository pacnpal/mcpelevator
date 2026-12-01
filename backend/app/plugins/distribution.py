"""Public registry v1 contract and data-only inspection shared with registry tooling."""

import hashlib
import json
from typing import Annotated, Literal

from app.account_setup.providers import parse_provider
from app.catalog.contributed import parse_catalog
from app.plugins.blueprints import (
    Installed,
    Name,
    Namespace,
    Package,
    Version,
    WireModel,
)
from app.plugins.mount import MAX_PACKAGE_BYTES, STATIC_LIMIT
from app.plugins.recipes import parse_recipe
from app.plugins.tool_policy import PolicyPackage
from pydantic import Field, RootModel, model_validator
from sdk.mcpe_recipe.publisher import MANIFEST_PATH_PATTERN

Coordinates = Annotated[
    str, Field(pattern=r"^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$", max_length=141)
]
Identity = Annotated[
    str,
    Field(
        pattern=r"^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*/[a-z][a-z0-9-]*$", max_length=161
    ),
]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Commit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
Number = Annotated[int, Field(gt=0)]
Label = Annotated[str, Field(min_length=1, max_length=200)]
WebLink = Annotated[str, Field(pattern=r"^https://[^\s]+$", max_length=2048)]
ASSET = "plugin.mcpe.json"
MAX_LISTINGS = 2048
SOURCE_COMMITS_PATH = "v2/sources.json"
TRUSTED_REPOSITORIES_PATH = "trusted-repositories.json"
PUBLISHED_INDEX_PATH = "v3/index.json"


class SourceCommits(RootModel):
    root: dict[Digest, Commit] = Field(max_length=MAX_LISTINGS, json_schema_extra={"additionalProperties": False})


class PublisherClaim(WireModel):
    namespace: Namespace
    owner_id: Number
    packages: dict[Name, Number] = Field(
        min_length=1, max_length=1024, json_schema_extra={"additionalProperties": False}
    )


class PackageInfo(WireModel):
    id: Identity
    version: Version
    host_api: Label
    contributions: list[Label] = Field(max_length=64)
    runtime: Literal["static", "python", "typescript", "command"]
    grants: list[Label] = Field(max_length=32)
    dependencies: dict[Identity, Version] = Field(
        max_length=16, json_schema_extra={"additionalProperties": False}
    )


class Release(PackageInfo):
    repository: Coordinates
    owner_id: Number
    repository_id: Number
    tag: str
    commit: Commit
    release_id: Number
    asset_name: Literal["plugin.mcpe.json"]
    asset_id: Number
    size: int = Field(gt=0, le=MAX_PACKAGE_BYTES)
    digest: Digest

    @model_validator(mode="after")
    def exact_tag(self):
        name = self.id.split("/")[1]
        if self.tag not in (f"{name}-v{self.version}", f"v{self.version}"):
            raise ValueError("Release tag must match the package name and version")
        return self


class ListingDetails(WireModel):
    summary: str = Field(min_length=1, max_length=512)
    license: Label
    support: WebLink
    reviewed_by: Label
    status: Literal["listed", "withdrawn"]
    reason: Label | None = None
    advisory: WebLink | None = None

    @model_validator(mode="after")
    def withdrawal_reason(self):
        if self.status == "withdrawn" and not (self.reason and self.advisory):
            raise ValueError("Withdrawals require a reason and advisory URL")
        return self


class Listing(Release, ListingDetails):
    pass


class RepositoryPackage(PackageInfo):
    repository: Coordinates
    owner_id: Number
    repository_id: Number
    path: Annotated[str, Field(max_length=1024, pattern=MANIFEST_PATH_PATTERN)]
    size: int = Field(gt=0, le=MAX_PACKAGE_BYTES)
    digest: Digest


class RepositoryListing(RepositoryPackage, ListingDetails):
    pass


class Index(WireModel):
    schema_version: Literal[1]
    entries: list[Listing] = Field(max_length=MAX_LISTINGS)

    @model_validator(mode="after")
    def unique_versions(self):
        if len({(entry.id, entry.version) for entry in self.entries}) != len(
            self.entries
        ):
            raise ValueError("Duplicate plugin ID and version in registry")
        return self


class RepositoryIndex(Index):
    schema_version: Literal[2]
    entries: list[RepositoryListing] = Field(max_length=MAX_LISTINGS)


class PinnedListing(RepositoryListing):
    commit: Commit
    publisher_trusted: bool = False


class PublishedIndex(RepositoryIndex):
    schema_version: Literal[3]
    registry_commit: Commit
    entries: list[PinnedListing] = Field(max_length=MAX_LISTINGS)


def inspect_package(data):
    if len(data) > MAX_PACKAGE_BYTES:
        raise ValueError("Package exceeds the gateway size limit")
    doc = json.loads(data)
    if not isinstance(doc, dict):
        raise TypeError("Expected a packed JSON object")
    digest = hashlib.sha256(data).hexdigest()
    runtime = "static"
    if doc.get("point") == "server.setup@1":
        bundle = parse_provider(data, digest)
        pkg = bundle.provider
        namespace, name, version = pkg.namespace, pkg.name, pkg.version
        points, runtime = [pkg.point], "command"
    else:
        contributions = doc.get("contributes", [])
        if not isinstance(contributions, list) or not all(
            isinstance(p, dict) for p in contributions
        ):
            raise ValueError("Invalid package contributions")
        points = sorted(
            {
                p.get("point", "")
                for p in contributions
                if isinstance(p.get("point"), str)
            }
        )
        if points == ["client.recipe@1"]:
            bundle = parse_recipe(data, digest)
            name = bundle.recipe["name"]
        elif points == ["catalog.source@1"]:
            bundle = parse_catalog(data, digest)
            name = bundle.manifest.name
        else:
            model = PolicyPackage if points == ["tool.policy@1"] else Package
            package = model.model_validate_json(data)
            bundle = Installed(package, digest)
            name = package.name
            if getattr(package, "worker", None):
                runtime = package.worker.runtime
            if getattr(package, "contracts", None):
                points.append("contract")
        namespace, version = doc["id"], doc["version"]
    if not isinstance(bundle, Installed) and len(data) > STATIC_LIMIT:
        raise ValueError("Package exceeds its contribution kind's size limit")
    info = PackageInfo(
        id=f"{namespace}/{name}",
        version=version,
        host_api=doc.get("hostApi", "^1.0.0"),
        contributions=points,
        runtime=runtime,
        grants=bundle.pin["grants"],
        dependencies=doc.get("requires", {}),
    )
    return bundle, info
