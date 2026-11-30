"""Resolve declarative skills using only the reviewed publication's public assets."""

from app.plugins.blueprints import SkillPack, WorkflowStep, package_pins
from app.plugins.notebook_comparison import TOOL
from app.plugins.publication_runtime import tool_bindings
from fastapi import HTTPException
from fastmcp.skills import Skill


def effective_tools(names, server):
    disabled = set(server.disabled_tools or ()) if server else set()
    overrides = (server.tool_overrides or {}) if server else {}
    return tool_bindings(names, disabled, overrides)


def skill_snapshot(key, packages, plan, server, *, comparison=None):
    result = []
    total_bytes = 0
    selected_steps = {n.step for n in plan.publication.workflow or []}
    if comparison:
        selected_steps.add(comparison["step"])
    for package in packages.values():
        lab_steps = {
            f"{package.package.id}/{step.id}"
            for step in package.package.contributes
            if isinstance(step, WorkflowStep) and step.target == key
        }
        if lab_steps and lab_steps.isdisjoint(selected_steps):
            continue
        for spec in package.package.contributes:
            if not isinstance(spec, SkillPack) or spec.target != key:
                continue
            try:
                pins = package_pins(package, packages)
            except HTTPException:
                # A mounted pack with an unavailable versioned peer is inactive.
                continue
            if "server.publish" not in package.package.requests:
                raise HTTPException(403, "Skill publication grant required")
            instructions = spec.instructions
            if spec.prompt:
                prompt = plan.publication.messages.get(spec.prompt)
                if prompt is None:
                    continue
                instructions += "\n\n" + prompt
            if not set(spec.tools) <= set(plan.tools):
                continue
            bindings = effective_tools(spec.tools, server)
            if None in bindings.values():
                continue
            tools = list(bindings.values())
            if tools:
                instructions += "\n\nTools: " + ", ".join(tools)
            files = spec.files
            if comparison and TOOL in spec.tools:
                if "units.txt" in files:
                    raise HTTPException(422, "Comparison units.txt is supplied by the selected step")
                files = {**files, "units.txt": f"Report comparisons in {comparison['units']}.\n"}
            try:
                skill = Skill(
                    name=spec.id,
                    description=spec.description,
                    instructions=instructions,
                    files=files,
                )
            except ValueError:
                raise HTTPException(
                    422, f"Invalid skill files or metadata: {spec.id}"
                ) from None
            total_bytes += sum(len(data) for data in skill.files.values())
            if total_bytes > 1024 * 1024 or len(result) >= 128:
                raise HTTPException(
                    413, "Publication skills exceed 128 skills or 1 MiB"
                )
            uris = {file.uri for file in skill.manifest.to_mcp_skill().resources}
            manifest_uri = f"skill://{spec.id}/_manifest"
            if manifest_uri in uris:
                raise HTTPException(409, f"Reserved skill resource: {manifest_uri}")
            collisions = (uris | {manifest_uri}).intersection(plan.resources)
            if collisions:
                raise HTTPException(
                    409, f"Duplicate publication resource: {min(collisions)}"
                )
            result.append(
                {
                    "name": spec.id,
                    "origin": package.id,
                    "pins": pins,
                    "grants": package.package.requests,
                    "tools": tools,
                    "bindings": bindings,
                    "files": {
                        path: data.decode() for path, data in skill.files.items()
                    },
                }
            )
    return result


def skill_changes(skills, previous, approved):
    def previous_files(skill):
        if all(
            key in approved
            and set(pin["grants"]) <= set(approved[key].package.requests)
            for key, pin in skill["pins"].items()
        ):
            return skill["files"]
        return {}

    def review(skill, change, before):
        return {
            "name": skill["name"],
            "origin": skill["origin"],
            "grants": skill["grants"],
            "tools": skill["tools"],
            "change": change,
            "files": {} if change == "removed" else skill["files"],
            "previous_files": previous_files(before) if before else {},
        }

    old = {s["name"]: s for s in previous}
    result = []
    for skill in skills:
        before = old.pop(skill["name"], None)
        if before == skill:
            result.append(review(skill, "unchanged", None))
        else:
            result.append(review(skill, "modified" if before else "added", before))
    result.extend(review(skill, "removed", skill) for skill in old.values())
    return result
