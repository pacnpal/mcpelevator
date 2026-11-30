"""Read bounded, self-contained blueprint packages from the operator's plugin mount."""

import hashlib
from collections import Counter
from dataclasses import dataclass
from typing import Annotated, Literal

from app.db import repo
from app.plugins.controller_contract import Controller, GRANTS
from app.plugins.mount import MAX_PACKAGE_BYTES, manifests
from app.plugins.recipes import pin_key
from fastapi import HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)

Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*$", max_length=80)]
Namespace = Annotated[
    str, Field(pattern=r"^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*$", max_length=80)
]
Version = Annotated[
    str,
    Field(
        pattern=r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$", max_length=40
    ),
]


class WireModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Worker(WireModel):
    runtime: Literal["python", "typescript"]
    source: str = Field(min_length=1, max_length=100_000)


FieldName = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]*$", max_length=80)]


ScalarSettings = Annotated[
    dict[
        FieldName,
        Annotated[str, Field(max_length=32768)]
        | Annotated[int, Field(ge=-(2**53 - 1), le=2**53 - 1)]
        | bool,
    ],
    Field(max_length=64),
]
settings_adapter = TypeAdapter(ScalarSettings)


class SettingsMap(WireModel):
    type: Literal["object"]
    additionalProperties: Literal[True]


class Property(WireModel):
    type: Literal["string", "integer", "boolean"]


class ObjectFields(WireModel):
    type: Literal["object"]
    properties: dict[FieldName, Property] = Field(max_length=64)
    required: list[FieldName] = Field(max_length=64)

    @model_validator(mode="after")
    def known_fields(self):
        if not set(self.required) <= self.properties.keys():
            raise ValueError("Required field is undeclared")
        return self

    def check(self, values):
        for key in self.required:
            if key not in values:
                raise HTTPException(422, {"field": key, "code": "required"})
        for key, value in values.items():
            prop = self.properties.get(key)
            if prop is None:
                raise HTTPException(422, {"code": "unknown_field"})
            if isinstance(prop, ObjectList):
                if not isinstance(value, list) or len(value) > 128:
                    raise HTTPException(
                        422, {"field": key, "code": "expected_bounded_list"}
                    )
                for item in value:
                    if not isinstance(item, dict):
                        raise HTTPException(
                            422, {"field": key, "code": "expected_object"}
                        )
                    prop.items.check(item)
                continue
            if isinstance(prop, SettingsMap):
                try:
                    settings_adapter.validate_python(value, strict=True)
                except ValidationError:
                    raise HTTPException(
                        422, {"field": key, "code": "expected_scalar_settings"}
                    ) from None
                continue
            expected = {"string": str, "integer": int, "boolean": bool}[prop.type]
            if type(value) is not expected:
                raise HTTPException(
                    422, {"field": key, "code": f"expected_{prop.type}"}
                )


class RowFields(ObjectFields):
    properties: dict[FieldName, Property | SettingsMap] = Field(max_length=64)


class ObjectList(WireModel):
    type: Literal["array"]
    items: RowFields


class InputSchema(ObjectFields):
    properties: dict[FieldName, Property | ObjectList] = Field(max_length=64)


ContractId = Annotated[
    str,
    Field(
        pattern=r"^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*/[a-z][a-z0-9-]*@[1-9][0-9]*$",
        max_length=172,
    ),
]


class Configuration(ObjectFields):
    additionalProperties: Literal[False] = False


class Implementation(WireModel):
    configuration: Configuration | None = None
    point: ContractId
    method: Name
    id: Name


class Blueprint(WireModel):
    uses: list[ContractId] = Field(default_factory=list, max_length=32)
    notebookProvider: str | None = Field(
        default=None, pattern=r"^[a-z][a-z0-9.-]*/[a-z][a-z0-9-]*$", max_length=161
    )
    editor: Literal["workflow"] | None = None
    id: Name
    point: Literal["server.blueprint@1"]
    inputSchema: InputSchema


class SkillPack(WireModel):
    point: Literal["skill.pack@1"]
    id: Name
    target: str = Field(max_length=161)
    description: str = Field(min_length=1, max_length=1024)
    instructions: str = Field(min_length=1, max_length=32_768)
    files: dict[str, str] = Field(default_factory=dict, max_length=128)
    prompt: str | None = None
    tools: list[str] = Field(default_factory=list, max_length=16)


class WorkflowStep(WireModel):
    target: str | None = Field(default=None, max_length=161)
    id: Name
    point: Literal["workflow.step@1"]
    input: Literal["string", "integer", "boolean"]
    output: Literal["string", "integer", "boolean"]


InvokeGrant = Annotated[
    str,
    Field(
        pattern=r"^workflow\.invoke:[a-z][a-z0-9.-]*/[a-z][a-z0-9-]*$", max_length=180
    ),
]


class DashboardCommand(WireModel):
    point: Literal["command@1"]
    id: Name
    operation: Literal["publication.resources"]


class TextControl(WireModel):
    type: Literal["text"]
    field: Literal["query"]
    label: str = Field(min_length=1, max_length=100)


class CommandButton(WireModel):
    command: Name
    label: str = Field(min_length=1, max_length=100)


class DashboardSlot(WireModel):
    point: Literal["ui.slot@1"]
    id: Name
    target: str = Field(max_length=161)
    slot: Literal["server.detail"]
    order: int = Field(default=0, ge=-1000, le=1000)
    title: str = Field(min_length=1, max_length=120)
    control: TextControl
    action: CommandButton


class OperationInput(ObjectFields):
    title: str = Field(pattern=r"^[A-Z][a-zA-Z0-9]*$", max_length=80)
    additionalProperties: Literal[False]

    @model_validator(mode="after")
    def single_workflow_value(self):
        if len(self.properties) != 1 or self.required != list(self.properties):
            raise ValueError("A workflow operation requires one named scalar input")
        return self


class Operation(WireModel):
    request: OperationInput
    response: Property
    errors: list[int] = Field(default_factory=list, max_length=0)


class Contract(WireModel):
    contract: ContractId
    methods: dict[Name, Operation] = Field(min_length=1, max_length=32)


class Package(WireModel):
    contracts: list[Contract] = Field(default_factory=list, max_length=32)
    manifestVersion: Literal[1]
    hostApi: Literal["^1.0.0"]
    id: Namespace
    name: Name
    version: Version
    requests: list[
        Literal[
            "server.name",
            "server.publish",
            "server.plan",
            "workspace.change",
            "registry.read", "external.reconcile", "credentials.bind", "credentials.oauth", "endpoints.declare", "principals.match",
            "publication.resources",
        ]
        | InvokeGrant
    ] = Field(max_length=32)
    requires: dict[str, Version] = Field(max_length=16)
    worker: Worker | None = None
    contributes: list[
        Blueprint
        | WorkflowStep
        | Implementation
        | SkillPack
        | DashboardCommand
        | DashboardSlot
        | Controller
    ] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def requires_executable_worker(self):
        if any(isinstance(entry, Controller) for entry in self.contributes):
            if (len(self.contributes) != 1 or not self.worker or self.requires or self.contracts
                    or len(set(self.requests)) != len(self.requests)
                    or not GRANTS <= set(self.requests) <= GRANTS | {"principals.match", "credentials.bind", "credentials.oauth"}
                    or (bool(self.contributes[0].oauth) != ("credentials.oauth" in self.requests))
                    or (any(f.kind == "secret" for f in self.contributes[0].fields) and
                        "credentials.bind" not in self.requests)):
                raise ValueError("Controllers require their own worker package and exact grants")
        if not self.contributes and not self.contracts:
            raise ValueError("Declare a contract or a contribution")
        if self.worker is None and any(
            isinstance(b, (Blueprint, WorkflowStep, Implementation))
            for b in self.contributes
        ):
            raise ValueError("Blueprints and workflow steps require a worker")
        return self


@dataclass(frozen=True)
class Installed:
    package: Package
    digest: str

    @property
    def id(self):
        return f"{self.package.id}/{self.package.name}"

    @property
    def blueprint_ids(self):
        return [
            f"{self.package.id}/{b.id}"
            for b in self.package.contributes
            if isinstance(b, Blueprint)
        ]

    @property
    def contribution_ids(self):
        return [
            f"{self.package.id}/{entry.id}"
            for entry in self.package.contributes
            if not isinstance(entry, SkillPack)
        ] + [
            descriptor.contract for descriptor in getattr(self.package, "contracts", ())
        ]

    @property
    def pin(self):
        return {"digest": self.digest, "grants": self.package.requests}

    @property
    def pin_key(self):
        return pin_key(self.package.id, self.package.name)

    def review(self, session):
        p = self.package
        return {
            "namespace": p.id,
            "name": p.name,
            "version": p.version,
            **self.pin,
            "enabled": repo.setting_get(session, self.pin_key) == self.pin,
            **({"controller": True} if any(isinstance(c, Controller) for c in p.contributes) else {}),
        }




def packages(manifest_type=Package, *, root=None, inventory=False) -> list[Installed]:
    found = []
    for path in manifests(root, inventory=inventory):
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open("rb") as stream:
                data = stream.read(MAX_PACKAGE_BYTES + 1)
            if len(data) > MAX_PACKAGE_BYTES:
                continue
            package = manifest_type.model_validate_json(data)
        except (OSError, ValidationError):
            continue
        if (package.id, package.name) == (path.parent.name, path.stem):
            found.append(Installed(package, hashlib.sha256(data).hexdigest()))
    return found


def collisions(entries):
    counts = Counter(key for item in entries for key in item.contribution_ids)
    return {key for key, count in counts.items() if count > 1}


def contract_method(provider, implementation, approved):
    for peer_id, version in provider.package.requires.items():
        peer = approved.get(peer_id)
        if peer is None or peer.package.version != version:
            continue
        for descriptor in peer.package.contracts:
            if descriptor.contract == implementation.point:
                return descriptor.methods.get(implementation.method)
    return None


def validate_activation(candidate, installed, session):
    approved = {item.id: item for item in installed if item.review(session)["enabled"]}
    approved[candidate.id] = candidate
    if isinstance(candidate.package, Package):
        for descriptor in candidate.package.contracts:
            if descriptor.contract.split("/")[0] != candidate.package.id:
                raise HTTPException(
                    409, "Contract must belong to the declaring namespace"
                )
    peer_targets = {
        key
        for peer in approved.values()
        if peer.id == candidate.id or peer.id in candidate.package.requires
        for key in peer.blueprint_ids
    }
    commands = {
        entry.id: entry
        for entry in candidate.package.contributes
        if isinstance(entry, DashboardCommand)
    }
    for command in commands.values():
        if command.operation not in candidate.package.requests:
            raise HTTPException(409, f"Command requires {command.operation}")
    for entry in candidate.package.contributes:
        if (
            isinstance(entry, Implementation)
            and contract_method(candidate, entry, approved) is None
        ):
            raise HTTPException(
                409,
                f"Missing declared operation {entry.point} {entry.method} in the required packages",
            )
        if isinstance(entry, DashboardSlot) and (
            entry.target not in peer_targets or entry.action.command not in commands
        ):
            raise HTTPException(
                409, "Dashboard slot requires a blueprint peer and a declared command"
            )
        if (
            isinstance(entry, WorkflowStep)
            and entry.target
            and (
                entry.target not in peer_targets
                or f"workflow.invoke:{candidate.package.id}/{entry.id}"
                not in candidate.package.requests
            )
        ):
            raise HTTPException(
                409, "Lab step requires a blueprint peer and invocation grant"
            )
        if not isinstance(entry, SkillPack):
            continue
        if "server.publish" not in candidate.package.requests:
            raise HTTPException(409, "Skill pack requires server.publish")
        if entry.target not in peer_targets:
            raise HTTPException(409, "Skill target requires an explicit blueprint peer")
    skill_names = set()
    for item in approved.values():
        for entry in item.package.contributes:
            if isinstance(entry, SkillPack):
                identity = (entry.target, entry.id)
                if identity in skill_names:
                    raise HTTPException(
                        409, f"Duplicate skill for {entry.target}: {entry.id}"
                    )
                skill_names.add(identity)
    ambiguous = collisions(approved.values())
    if isinstance(candidate.package, Package):
        for descriptor in candidate.package.contracts:
            if descriptor.contract in ambiguous:
                raise HTTPException(409, f"Duplicate contract: {descriptor.contract}")
    for dep in dependencies(candidate, {item.id: item for item in installed}).values():
        if dep.id not in approved:
            raise HTTPException(409, f"Unapproved dependency: {dep.id}")
        for contribution in dep.package.contributes:
            key = f"{dep.package.id}/{contribution.id}"
            if not isinstance(contribution, SkillPack) and key in ambiguous:
                kind = (
                    "workflow step"
                    if isinstance(contribution, WorkflowStep)
                    else "blueprint"
                )
                raise HTTPException(409, f"Duplicate {kind}: {key}")


def dependencies(candidate, by_id):
    resolved = {}

    def visit(item, chain):
        if item.id in chain:
            raise HTTPException(
                409, "Dependency cycle: " + " -> ".join((*chain, item.id))
            )
        if item.id in resolved:
            return
        if len(chain) >= 32:
            raise HTTPException(409, "Dependency depth exceeded")
        for key in sorted(item.package.requires):
            dep = by_id.get(key)
            version = item.package.requires[key]
            if dep is None or dep.package.version != version:
                path = " -> ".join((*chain, item.id, f"{key}@{version}"))
                raise HTTPException(409, f"Unsatisfied dependency: {path}")
            visit(dep, (*chain, item.id))
        resolved[item.id] = item

    visit(candidate, ())
    return resolved


def approved_packages(session, root=None):
    approved = {p.id: p for p in packages(root=root) if p.review(session)["enabled"]}
    ambiguous = collisions(approved.values())
    return {
        k: p for k, p in approved.items() if ambiguous.isdisjoint(p.contribution_ids)
    }


def package_pins(installed, approved):
    return {k: p.pin for k, p in dependencies(installed, approved).items()}


def catalog(session, approved=None):
    if approved is None:
        approved = approved_packages(session)
    entries = {}
    for item in approved.values():
        try:
            dependencies(item, approved)
        except HTTPException:
            continue
        for blueprint in item.package.contributes:
            if isinstance(blueprint, Blueprint):
                entries[f"{item.package.id}/{blueprint.id}"] = (item, blueprint)
    return entries
