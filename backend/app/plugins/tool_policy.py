"""Declarative policy packages. Only host code interprets these contributions."""

from typing import Annotated, Literal

from pydantic import Field

from app.plugins.blueprints import Name, Namespace, Version, WireModel

ToolName = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")]


class ToolPolicy(WireModel):
    id: Name
    point: Literal["tool.policy@1"]
    deny: list[ToolName] = Field(max_length=256)


class PolicyPackage(WireModel):
    manifestVersion: Literal[1]
    hostApi: Literal["^1.0.0"]
    id: Namespace
    name: Name
    version: Version
    requests: list[str] = Field(max_length=0)
    requires: dict[str, Version] = Field(max_length=0)
    contributes: list[ToolPolicy] = Field(min_length=1, max_length=32)
