import argparse
import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import CONTRACT, compat, manifest, validate
from .author import run_fixture, scaffold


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


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def preview(url, payload):
    if not url.startswith(("http://", "https://")):
        raise ValueError("HTTP preview URL required")
    headers = {"Content-Type": "application/json"}
    if token := os.environ.get("MCPE_PREVIEW_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, data=payload.read_bytes(), headers=headers, method="POST")
    try:
        with build_opener(NoRedirect()).open(request, timeout=25) as response:
            return response.read(1024 * 1024).decode()
    except HTTPError as exc:
        raise ValueError(
            f"Preview returned {exc.code}: {exc.read(4096).decode(errors='replace')}"
        ) from None


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    compat.add_arguments(
        commands.add_parser("compat", help="Check a candidate contract against a baseline")
    )
    init = commands.add_parser("init")
    init.add_argument("directory", type=Path, nargs="?", default=Path("."))
    init.add_argument("--template", choices=["recipe", "blueprint"], default="recipe")
    fixture = commands.add_parser("test")
    fixture.add_argument("bundle", type=Path)
    fixture.add_argument("fixture", type=Path)
    commands.add_parser("validate").add_argument("recipe", type=Path)
    commands.add_parser("pack").add_argument("recipe", type=Path)
    blueprint = commands.add_parser("pack-blueprint")
    blueprint.add_argument("manifest", type=Path)
    blueprint.add_argument("worker", type=Path)
    skills = commands.add_parser("pack-skills")
    skills.add_argument("manifest", type=Path)
    skills.add_argument("guide", type=Path)
    client = commands.add_parser("preview")
    client.add_argument("url")
    client.add_argument("payload", type=Path)
    generate = commands.add_parser("bindings")
    generate.add_argument("namespace")
    generate.add_argument("--descriptor", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "compat":
            return compat.run(args)
        if args.command == "init":
            scaffold(args.directory, args.template)
            return
        if args.command == "test":
            run_fixture(args.bundle, args.fixture)
            print("Fixture passed")
            return
        if args.command == "preview":
            print(preview(args.url, args.payload))
            return
        if args.command == "bindings":
            descriptor = (
                json.loads(args.descriptor.read_text(encoding="utf-8"))
                if args.descriptor
                else CONTRACT
            )
            print(bindings(args.namespace, descriptor))
            return
        if args.command == "pack-skills":
            document = json.loads(args.manifest.read_text(encoding="utf-8"))
            entry, = document["contributes"]
            if entry["point"] != "skill.pack@1":
                raise ValueError("Expected one skill.pack@1 contribution")
            entry["instructions"] = args.guide.read_bytes().decode("utf-8")
            print(json.dumps(document))
            return
        if args.command == "pack-blueprint":
            if args.worker.suffix != ".py":
                raise ValueError("Expected Python blueprint source (.py)")
            document = json.loads(args.manifest.read_text(encoding="utf-8"))
            source = args.worker.read_text(encoding="utf-8")
            adapter = Path(__file__).with_name("worker.py").read_text(encoding="utf-8")
            document["worker"] = {
                "runtime": "python",
                "source": source
                + "\n"
                + adapter
                + "\n_serve(globals().get('preview'), globals().get('invoke'))\n",
            }
            print(json.dumps(document, sort_keys=True, separators=(",", ":")))
            return
        recipe = json.loads(args.recipe.read_text(encoding="utf-8"))
        if args.command == "validate":
            validate(recipe)
            print("Valid client recipe")
            return
        recipe = manifest(recipe)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(recipe, sort_keys=True, separators=(",", ":")))
