import argparse
import json
import re
from pathlib import Path

from . import CONTRACT, manifest


def bindings(namespace: str, descriptor: dict) -> str:
    fields = descriptor["properties"]
    name = descriptor["title"]
    if not re.fullmatch(r"[A-Z][A-Za-z0-9]*", name):
        raise ValueError("Invalid type name")
    ns = CONTRACT["properties"]["namespace"]
    if len(namespace) > ns["maxLength"] or not re.fullmatch(ns["pattern"], namespace):
        raise ValueError("Invalid namespace")
    if descriptor["type"] != "object" or set(fields) != set(descriptor["required"]):
        raise ValueError("Expected a descriptor with required string properties")
    lines = [
        "from typing import Literal, TypedDict",
        "",
        "",
        f"{name} = TypedDict({json.dumps(name)}, {{",
    ]
    for key, rule in sorted(fields.items()):
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*", key):
            raise ValueError("Invalid field name")
        if not (isinstance(rule.get("const"), str) or rule.get("type") == "string"):
            raise ValueError(f"Unsupported property: {key}")
        literal = namespace if key == "namespace" else rule.get("const")
        annotation = f"Literal[{json.dumps(literal)}]" if literal is not None else "str"
        lines.append(f"    {json.dumps(key)}: {annotation},")
    lines.append("})")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("pack").add_argument("recipe", type=Path)
    generate = commands.add_parser("bindings")
    generate.add_argument("namespace")
    generate.add_argument("--descriptor", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "bindings":
            descriptor = (
                json.loads(args.descriptor.read_text(encoding="utf-8"))
                if args.descriptor
                else CONTRACT
            )
            print(bindings(args.namespace, descriptor))
            return
        recipe = manifest(json.loads(args.recipe.read_text(encoding="utf-8")))
    except (ValueError, TypeError, KeyError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(recipe, sort_keys=True, separators=(",", ":")))
