"""Typed workflow steps in a published tool."""

from collections import Counter
from graphlib import CycleError, TopologicalSorter
from typing import Annotated

from app.plugins.blueprints import Name, WireModel, WorkflowStep, package_pins
from fastapi import HTTPException
from pydantic import Field


class Node(WireModel):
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


def providers(builder, approved, blueprint=None):
    result = {
        f"{package.package.id}/{step.id}": (package, step)
        for dep in builder.package.requires
        if (package := approved.get(dep)) is not None
        for step in package.package.contributes
        if isinstance(step, WorkflowStep) and not step.target
    }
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


def editor_metadata(blueprint, builder, approved):
    if blueprint.editor != "workflow":
        return {}
    return {
        **(
            {"notebookProvider": blueprint.notebookProvider}
            if blueprint.notebookProvider
            else {}
        ),
        "workflowSteps": [
            {"id": key, "input": step.input, "output": step.output}
            for key, (package, step) in sorted(
                providers(builder, approved, blueprint).items()
            )
            if invocation_granted(key, builder, package, step)
        ],
    }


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
        granted_step(node.step, builder, steps)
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
