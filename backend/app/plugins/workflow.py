"""Typed workflow steps in a published tool."""

from collections import Counter
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from typing import Annotated

from app.plugins.blueprints import (
    Configuration,
    Implementation,
    Name,
    ScalarSettings,
    WireModel,
    WorkflowStep,
    contract_method,
    package_pins,
)
from fastapi import HTTPException
from pydantic import Field


class Node(WireModel):
    config: ScalarSettings | None = Field(default=None, exclude_if=lambda v: v is None)
    id: Name
    source: str = Field(max_length=80)
    step: str = Field(max_length=161)
    prefix: str = Field(max_length=1024)


Graph = Annotated[list[Node], Field(min_length=1, max_length=32)]


def scalar(kind, value):
    expected = {"string": str, "integer": int, "boolean": bool}[kind]
    if type(value) is not expected:
        raise ValueError("Unexpected workflow value type")
    if kind == "string" and len(value) > 32768:
        raise ValueError("Workflow text too long")
    if kind == "integer" and abs(value) > (2**53 - 1):
        raise ValueError("Workflow integer outside portable range")
    return value


@dataclass(frozen=True)
class BoundOperation:
    point: str
    method: str
    field: str
    input: str
    output: str
    configuration: Configuration | None
    target: None = None


def providers(builder, approved, blueprint=None):
    result = {}
    for dep in builder.package.requires:
        package = approved.get(dep)
        if package is None:
            continue
        for step in package.package.contributes:
            key = f"{package.package.id}/{step.id}"
            if isinstance(step, WorkflowStep) and not step.target:
                result[key] = (package, step)
            if (
                isinstance(step, Implementation)
                and blueprint
                and step.point in blueprint.uses
            ):
                method = contract_method(package, step, approved)
                if method is not None:
                    field = method.request.required[0]
                    result[key] = (
                        package,
                        BoundOperation(
                            step.point,
                            step.method,
                            field,
                            method.request.properties[field].type,
                            method.response.type,
                            step.configuration,
                        ),
                    )
    if blueprint and blueprint.notebookProvider:
        target = f"{builder.package.id}/{blueprint.id}"
        for package in approved.values():
            if package.package.requires.get(builder.id) != builder.package.version:
                continue
            try:
                package_pins(package, approved)
            except HTTPException:
                continue
            for step in package.package.contributes:
                if isinstance(step, WorkflowStep) and step.target == target:
                    result[f"{package.package.id}/{step.id}"] = (package, step)
    return result


def invocation_granted(key, builder, package, step):
    grants = package.package.requests if step.target else builder.package.requests
    return "workflow.invoke:" + key in grants


def granted_steps(blueprint, builder, approved):
    choices = []
    for key, (provider, step) in sorted(
        providers(builder, approved, blueprint).items()
    ):
        if not invocation_granted(key, builder, provider, step):
            continue
        choice = {"id": key, "input": step.input, "output": step.output}
        if isinstance(step, BoundOperation):
            choice.update(contract=step.point, method=step.method)
            if step.configuration:
                choice["configuration"] = step.configuration.model_dump(
                    exclude_unset=True
                )
        choices.append(choice)
    return choices


def editor_metadata(blueprint, builder, approved):
    if blueprint.editor != "workflow":
        return {}
    result = {"workflowSteps": granted_steps(blueprint, builder, approved)}
    if blueprint.notebookProvider:
        result["notebookProvider"] = blueprint.notebookProvider
    return result


def granted_step(key, builder, steps):
    if key not in steps:
        raise HTTPException(422, f"Missing workflow step: {key}")
    if not invocation_granted(key, builder, *steps[key]):
        raise HTTPException(403, f"Invocation grant required: {key}")
    return steps[key]


def resolve_steps(graph, builder, approved, blueprint=None):
    steps = providers(builder, approved, blueprint)
    seen = set()
    for node in graph:
        if node.id in seen:
            raise HTTPException(422, f"Duplicate workflow node: {node.id}")
        seen.add(node.id)
        _, step = granted_step(node.step, builder, steps)
        if isinstance(step, BoundOperation) and node.prefix:
            raise HTTPException(422, f"Use the declared configuration for {node.step}")
        if isinstance(step, BoundOperation) and step.configuration:
            step.configuration.check(node.config or {})
        elif node.config:
            raise HTTPException(422, f"Step has no configuration: {node.step}")
    for node in graph:
        if node.source and node.source not in seen:
            raise HTTPException(422, f"Missing workflow node: {node.source}")
    if max(Counter(n.source for n in graph).values()) > 4:
        raise HTTPException(422, "Workflow fan-out exceeds 4")
    depths = {"": 0}
    outputs = {"": "string"}
    for node in ordered_nodes(graph):
        _, step = steps[node.step]
        incoming = outputs[node.source]
        if incoming != step.input:
            source = node.source or "workflow input"
            raise HTTPException(
                422,
                f"Input to {node.id} requires {step.input}; {source} supplies {incoming}",
            )
        outputs[node.id] = step.output
        depths[node.id] = depths[node.source] + 1
        if depths[node.id] > 8:
            raise HTTPException(422, "Workflow depth exceeds 8")
    return steps


def ordered_nodes(graph):
    by_id = {n.id: n for n in sorted(graph, key=lambda n: n.id)}
    sorter = TopologicalSorter(
        {key: [n.source] if n.source else [] for key, n in by_id.items()}
    )
    try:
        return [by_id[key] for key in sorter.static_order()]
    except CycleError:
        raise HTTPException(422, "Recursive workflow") from None
