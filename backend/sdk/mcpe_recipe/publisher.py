"""Discover and pack mcpelevator plugins from YAML in immediate subdirectories."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import tempfile

import yaml

from . import manifest as recipe_manifest
from .package_check import check_package

NAME = re.compile(r"[a-z][a-z0-9-]{0,79}")
NAMESPACE = re.compile(r"[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*")
VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")
FIELDS = {
    "name",
    "namespace",
    "version",
    "summary",
    "license",
    "support",
    "manifest",
    "worker",
    "guide",
}


class ManifestLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.events.AliasEvent):
            raise ValueError("YAML aliases are not supported")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key, _ in node.value:
            if (
                not isinstance(key, yaml.ScalarNode)
                or key.tag != "tag:yaml.org,2002:str"
            ):
                raise ValueError("Use string keys in plugin YAML")
            if key.value in seen:
                raise ValueError(f"Duplicate YAML field: {key.value}")
            seen.add(key.value)
        return super().construct_mapping(node, deep)


def manifest_path(path):
    parts = path.split("/")
    return (
        len(parts) == 2
        and all(p and not p.startswith(".") for p in parts)
        and parts[-1].lower().endswith((".yml", ".yaml"))
    )


def descriptor(data):
    """Return plugin metadata, or None for unrelated YAML configuration."""
    if len(data) > 131072:
        raise ValueError("plugin YAML exceeds 128 KiB")
    root = yaml.compose(data, Loader=yaml.BaseLoader)
    if not isinstance(root, yaml.MappingNode):
        return None
    keys = {k.value for k, _ in root.value if isinstance(k, yaml.ScalarNode)}
    if "manifest" not in keys and not {"name", "namespace", "version"} <= keys:
        return None
    doc = yaml.load(data, Loader=ManifestLoader)
    if not isinstance(doc, dict) or doc.keys() - FIELDS:
        raise ValueError("Expected a plugin descriptor with supported fields")
    for key in ("name", "namespace", "version", "summary", "license", "support"):
        if not isinstance(doc.get(key), str) or not doc[key].strip():
            raise ValueError(f"{key} must be a nonempty string")
    if (
        not NAME.fullmatch(doc["name"])
        or not NAMESPACE.fullmatch(doc["namespace"])
        or len(doc["namespace"]) > 80
    ):
        raise ValueError("Invalid plugin name or namespace")
    if not VERSION.fullmatch(doc["version"]) or len(doc["version"]) > 40:
        raise ValueError("Use a three-part version string")
    if (
        len(doc["summary"]) > 512
        or len(doc["license"]) > 200
        or len(doc["support"]) > 2048
        or not re.fullmatch(r"https://[^\s]+", doc["support"])
    ):
        raise ValueError("Check the listing summary, license and HTTPS support URL")
    manifest = doc.get("manifest")
    if (
        not isinstance(manifest, dict)
        or {"namespace", "id", "name", "version", "worker"} & manifest.keys()
    ):
        raise ValueError(
            "Define identity, version and worker once at the top of plugin YAML"
        )
    if "worker" in doc and "guide" in doc:
        raise ValueError("Choose a worker or a skill guide")
    return doc


def local_plugins():
    plugins = {}
    for path in sorted(Path(".").glob("*/*")):
        if (
            not manifest_path(path.as_posix())
            or not path.is_file()
            or any(part.is_symlink() for part in (path, *path.parents))
        ):
            continue
        with path.open("rb") as stream:
            doc = descriptor(stream.read(131073))
        if doc is not None:
            name = doc["name"]
            if name in plugins:
                raise ValueError(f"Duplicate plugin name {name}")
            plugins[name] = path, doc
    return plugins


def source_file(doc):
    """A descriptor can reference one ordinary text file inside its own folder."""
    field = "worker" if "worker" in doc else "guide" if "guide" in doc else None
    if field is None:
        return None
    path = doc[field]
    if (not isinstance(path, str) or not path or "\\" in path or
            any(part in {"", ".", ".."} for part in path.split("/"))):
        raise ValueError(f"{field} must be a relative path inside the plugin directory")
    return path


def pack_source(doc, source=None):
    """Build SDK package bytes from YAML and UTF-8 source without running the plugin."""
    manifest = {**doc["manifest"], "name": doc["name"], "version": doc["version"]}
    recipe = manifest.get("kind") == "client.recipe@1"
    identifier = "namespace" if recipe or manifest.get("point") == "server.setup@1" else "id"
    manifest[identifier] = doc["namespace"]
    filename = source_file(doc)
    if recipe:
        if filename:
            raise ValueError("A static client recipe cannot declare a worker or guide")
        manifest = recipe_manifest(manifest)
    elif filename is not None:
        if source is None:
            raise ValueError(f"Missing plugin file: {filename}")
        contents = source.decode("utf-8")
        if "worker" in doc:
            runtime = {".py": "python", ".mts": "typescript"}.get(Path(filename).suffix)
            if runtime is None:
                raise ValueError("Expected a .py or .mts worker")
            if runtime == "python":
                contents = contents.replace("\r\n", "\n").replace("\r", "\n")
                adapter = Path(__file__).with_name("worker.py").read_text(encoding="utf-8")
                contents += "\n" + adapter + "\n_serve(globals().get('preview'), globals().get('invoke'))\n"
            else:
                contents += "\n" + Path(__file__).with_name("worker.mjs").read_text(encoding="utf-8")
            manifest["worker"] = {"runtime": runtime, "source": contents}
        else:
            entry, = manifest["contributes"]
            if entry.get("point") != "skill.pack@1":
                raise ValueError("Expected one skill.pack@1 contribution")
            manifest["contributes"] = [{**entry, "instructions": contents}]
    return (json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def package(path, doc):
    filename = source_file(doc)
    if filename is None:
        return pack_source(doc)
    source = path.parent / filename
    if any(part.is_symlink() for part in (source, *source.parents)) or not source.is_file():
        raise ValueError(f"Expected an ordinary plugin file: {filename}")
    return pack_source(doc, source.read_bytes())


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=["list", "pack", "tag", "info", "directory"])
    cli.add_argument("name", nargs="?")
    args = cli.parse_args()
    try:
        plugins = local_plugins()
        if args.action == "list":
            for name in sorted(plugins):
                print(name)
            return
        name = args.name or (next(iter(plugins)) if len(plugins) == 1 else None)
        if name not in plugins:
            cli.error(
                "Choose a discovered plugin by name. Use 'list' to see available plugins."
            )
        path, d = plugins[name]
        tag = f"{d['name']}-v{d['version']}"
        if args.action == "directory":
            print(path.parent)
        elif args.action == "tag":
            print(tag)
        elif args.action == "info":
            print(
                json.dumps(
                    {
                        k: d[k]
                        for k in (
                            "namespace",
                            "name",
                            "version",
                            "summary",
                            "license",
                            "support",
                        )
                    }
                )
            )
        else:
            data = package(path, d)
            if d["manifest"].get("kind") != "client.recipe@1":
                check_package(data, d)
            output = Path("dist") / d["name"] / "plugin.mcpe.json"
            output.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as f:
                f.write(data)
            Path(f.name).replace(output)
            print(f"{tag}  {hashlib.sha256(data).hexdigest()}  {output}")
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        RecursionError,
        yaml.YAMLError,
    ) as exc:
        cli.exit(1, f"{exc}\n")
