"""Typed workflow steps in a published tool."""

from collections import Counter
from graphlib import CycleError, TopologicalSorter
from typing import Annotated

from app.plugins.blueprints import Name, WireModel, WorkflowStep
from fastapi import HTTPException
from pydantic import Field


class Node(WireModel):
    id: Name
    source: str = Field(max_length=80)
    step: str = Field(max_length=161)
    prefix: str = Field(max_length=1024)


Graph = Annotated[list[Node], Field(min_length=1, max_length=32)]


def providers(builder, approved):
    return {
        f"{package.package.id}/{step.id}": (package.package.worker, step)
        for dep in builder.package.requires
        if (package := approved.get(dep)) is not None
        for step in package.package.contributes
        if isinstance(step, WorkflowStep)
    }


def editor_metadata(blueprint, builder, approved):
    if blueprint.editor != "workflow":
        return {}
    return {
        "workflowSteps": [
            {"id": key, "input": step.input, "output": step.output}
            for key, (_, step) in sorted(providers(builder, approved).items())
            if "workflow.invoke:" + key in builder.package.requests
        ]
    }


def resolve_steps(graph, builder, approved):
    steps = providers(builder, approved)
    seen = set()
    for node in graph:
        if node.id in seen:
            raise HTTPException(422, f"Duplicate workflow node: {node.id}")
        seen.add(node.id)
        if node.step not in steps:
            raise HTTPException(422, f"Missing workflow step: {node.step}")
        if "workflow.invoke:" + node.step not in builder.package.requests:
            raise HTTPException(403, f"Invocation grant required: {node.step}")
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
