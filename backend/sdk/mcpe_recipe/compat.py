"""Offline compatibility checks for independent SDK authors."""

import argparse
import json
import re
from pathlib import Path


def same(left, right):
    # JSON booleans and numbers are distinct wire types.
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


TYPES = {
    "string": str,
    "integer": int,
    "boolean": bool,
    "null": type(None),
    "object": dict,
}
SCHEMA_KEYS = {
    "$id",
    "$schema",
    "title",
    "description",
    "default",
    "bundle",
    "type",
    "const",
    "pattern",
    "maxLength",
    "properties",
    "required",
    "additionalProperties",
}
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,127}")
SAFE_MAX = 2**53 - 1


def portable_int(value):
    return type(value) is int and abs(value) <= SAFE_MAX


def check_schema(rule, path):
    if not isinstance(rule, dict) or rule.keys() - SCHEMA_KEYS:
        return finding(
            "review", path, "Resolve references and review unsupported schema keywords."
        )
    if (
        "$schema" in rule
        and rule["$schema"] != "https://json-schema.org/draft/2020-12/schema"
    ):
        return finding("review", path, "Review the declared schema dialect.")
    if rule.get("type") not in TYPES and ("type" in rule or "const" not in rule):
        return finding("review", path, "Supply a supported type or constant.")
    if "maxLength" in rule and (
        not portable_int(rule["maxLength"]) or rule["maxLength"] < 0
    ):
        raise ValueError("Invalid length")
    if "const" in rule and not (
        rule["const"] is None
        or type(rule["const"]) in (str, bool)
        or portable_int(rule["const"])
    ):
        return finding(
            "review", path, "Review the portable representation of the constant."
        )
    if "pattern" in rule and not isinstance(rule["pattern"], str):
        raise ValueError("Invalid pattern")
    if type(rule.get("additionalProperties", True)) is not bool:
        return finding("review", path, "Review the schema for additional properties.")
    props = rule.get("properties", {})
    required = rule.get("required", [])
    if (
        not isinstance(props, dict)
        or not isinstance(required, list)
        or not set(required) <= props.keys()
    ):
        return finding(
            "review", path, "Review object declarations and required fields."
        )
    for key, child in props.items():
        if not NAME.fullmatch(key):
            raise ValueError("Invalid field name")
        issue = check_schema(child, path + "." + key)
        if issue:
            return issue
    return None


def shape(sender, receiver, path):
    if same(sender, receiver):
        return []
    if (
        sender.get("type") in TYPES
        and receiver.get("type") in TYPES
        and sender["type"] != receiver["type"]
    ):
        return [
            finding(
                "incompatible",
                path,
                "Keep the declared wire type or negotiate a new contract.",
            )
        ]
    if sender.get("type") == receiver.get("type") == "object":
        object_keys = {"type", "required", "properties", "additionalProperties"}
        # Identity, bundle metadata and omitted defaults must agree before
        # comparing fields. A const may constrain the entire object.
        extras = (sender.keys() | receiver.keys()) - object_keys
        if "const" in extras or any(
            k not in sender or k not in receiver or not same(sender[k], receiver[k])
            for k in extras
        ):
            return [
                finding(
                    "review",
                    path,
                    "Review changes to object constraints or references.",
                )
            ]
        required = set(receiver.get("required", [])) - set(sender.get("required", []))
        if required:
            return [
                finding(
                    "incompatible",
                    f"{path}.{key}",
                    "Allow omission or negotiate the new requirement.",
                )
                for key in sorted(required)
            ]
        src, dst = sender.get("properties", {}), receiver.get("properties", {})
        results = []
        for key in sorted(src.keys() | dst.keys()):
            field = f"{path}.{key}"
            if key in src and key in dst:
                results.extend(shape(src[key], dst[key], field))
            elif key in src and receiver.get("additionalProperties", True) is False:
                results.append(
                    finding(
                        "incompatible",
                        field,
                        "Omit this field or negotiate support before sending it.",
                    )
                )
            elif "default" in (src[key] if key in src else dst[key]):
                results.append(
                    finding(
                        "review", field, "Review default behavior for omitted values."
                    )
                )
            elif key in dst and sender.get("additionalProperties", True) is not False:
                results.append(
                    finding(
                        "review",
                        field,
                        "Check previously unconstrained values for this field.",
                    )
                )
            else:
                results.append(
                    finding(
                        "compatible",
                        field,
                        "The receiver accepts the sender's existing shape.",
                    )
                )
        if (
            sender.get("additionalProperties", True) is True
            and receiver.get("additionalProperties", True) is False
        ):
            results.append(
                finding(
                    "incompatible",
                    path,
                    "Continue accepting unknown fields or negotiate a closed shape.",
                )
            )
        return results
    return [finding("review", path, "Review the changed schema.")]


def compare(baseline, candidate):
    for doc in (baseline, candidate):
        if not isinstance(doc, dict):
            raise TypeError("Invalid descriptor")
        if "methods" not in doc:
            issue = check_schema(doc, "request")
            if issue:
                return [issue]
            continue
        if (
            doc.keys() != {"contract", "methods"}
            or not isinstance(doc["contract"], str)
            or not isinstance(doc["methods"], dict)
            or not doc["methods"]
        ):
            raise ValueError("Invalid contract")
        for name, method in doc["methods"].items():
            if not NAME.fullmatch(name) or not isinstance(method, dict):
                raise ValueError("Invalid method")
            if method.keys() - {"request", "response", "errors"}:
                return [
                    finding("review", name, "Review unrecognized method semantics.")
                ]
            if not isinstance(method.get("errors", []), list) or not all(
                portable_int(code) for code in method.get("errors", [])
            ):
                raise ValueError("Invalid error codes")
            for side in ("request", "response"):
                issue = check_schema(method[side], name + "." + side)
                if issue:
                    return [issue]
    if ("methods" in baseline) != ("methods" in candidate):
        raise ValueError("Mismatched descriptors")
    if "methods" not in baseline:
        return shape(baseline, candidate, "request")
    if baseline.keys() != candidate.keys() or baseline.get("contract") != candidate.get(
        "contract"
    ):
        return [
            finding(
                "review",
                "contract",
                "Verify that these descriptors identify the same contract.",
            )
        ]
    old, new = baseline["methods"], candidate["methods"]
    results = []
    for name in sorted(old.keys() | new.keys()):
        if name not in old:
            results.append(
                finding("compatible", name, "Existing consumers may omit this method.")
            )
        elif name not in new:
            results.append(
                finding(
                    "incompatible",
                    name,
                    "Keep the prior method or negotiate another contract.",
                )
            )
        else:
            results.extend(
                shape(old[name]["request"], new[name]["request"], name + ".request")
            )
            results.extend(
                shape(new[name]["response"], old[name]["response"], name + ".response")
            )
            if set(new[name].get("errors", [])) - set(old[name].get("errors", [])):
                results.append(
                    finding(
                        "incompatible",
                        name + ".errors",
                        "Negotiate new error codes before returning them.",
                    )
                )
    return results


def finding(status, field, action):
    return {"status": status, "field": field, "action": action}


def fixture_issue(value, rule, field):
    keys = {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "const",
        "maxLength",
        "default",
        "description",
        "title",
    }
    if rule.keys() - keys or type(rule.get("additionalProperties", True)) is not bool:
        return finding(
            "review", field, "Review fixture constraints outside the supported subset."
        )
    if "const" in rule and not same(value, rule["const"]):
        return finding("incompatible", field, "Use the declared constant.")
    if (
        "maxLength" in rule
        and isinstance(value, str)
        and len(value) > rule["maxLength"]
    ):
        return finding(
            "incompatible", field, "Keep the string within the declared length."
        )
    kind = rule.get("type")
    expected = TYPES
    if kind is None and "const" in rule:
        return None
    if kind not in expected:
        return finding("review", field, "Review the fixture against the schema.")
    if type(value) is not expected[kind]:
        return finding("incompatible", field, "Use the declared wire type.")
    if kind == "integer" and not portable_int(value):
        return finding(
            "incompatible",
            field,
            "Use an integer in the portable JavaScript safe range.",
        )
    if kind == "object":
        props = rule.get("properties", {})
        for key in rule.get("required", []):
            if key not in value:
                return finding(
                    "incompatible", field + "." + key, "Supply the required field."
                )
        for key in value:
            if key in props:
                issue = fixture_issue(value[key], props[key], field + "." + key)
                if issue:
                    return issue
            elif rule.get("additionalProperties", True) is False:
                return finding("incompatible", field, "Omit the unknown field.")
    return None


def replay(sender, receiver, fixtures, results):
    if not isinstance(fixtures, list) or not fixtures:
        raise ValueError("Expected at least one fixture")
    passed = 0
    for sample in fixtures:
        if (
            not isinstance(sample, dict)
            or not sample.keys() & {"request", "response", "error"}
            or sample.keys() - {"method", "request", "response", "error"}
        ):
            raise ValueError("Expected a method and a fixture")
        if "response" in sample and "error" in sample:
            raise ValueError("Expected one outcome")
        if "error" in sample and not portable_int(sample["error"]):
            raise ValueError("Invalid fixture error")
        name = sample["method"]
        if name not in sender["methods"] and name not in receiver["methods"]:
            raise ValueError("Unknown archived method")
        if any(name not in doc["methods"] for doc in (sender, receiver)):
            results.append(
                finding(
                    "incompatible",
                    name,
                    "Provide the archived operation before replaying its fixture.",
                )
            )
            continue
        if "error" in sample and any(
            sample["error"] not in doc["methods"][name].get("errors", [])
            for doc in (sender, receiver)
        ):
            results.append(
                finding(
                    "incompatible",
                    name + ".errors",
                    "Declare or negotiate the archived error code.",
                )
            )
            continue
        for side in ("request", "response"):
            if side not in sample:
                continue
            for doc in (sender, receiver):
                issue = fixture_issue(
                    sample[side], doc["methods"][name][side], name + "." + side
                )
                if issue:
                    results.append(issue)
                    break
            else:
                continue
            break
        else:
            passed += 1
    return passed


def read_json(path):
    with path.open("rb") as stream:
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("File too large")

    def reject_number(_):
        raise ValueError("Only portable integer literals are supported")

    return json.loads(
        data.decode("utf-8"), parse_float=reject_number, parse_constant=reject_number
    )


def add_arguments(parser):
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument(
        "--reverse",
        action="store_true",
        help="Check a candidate consumer against the baseline provider",
    )
    parser.add_argument("--fixtures", type=Path)


def run(args):
    passed = 0
    results = []
    try:
        old, new = [read_json(path) for path in (args.baseline, args.candidate)]
        results = compare(new, old) if args.reverse else compare(old, new)
        if args.fixtures:
            passed = replay(old, new, read_json(args.fixtures), results)
    except (KeyError, TypeError, AttributeError, ValueError, OSError, RecursionError):
        results.append(
            finding(
                "review",
                "contract",
                "Check the descriptors and archived fixture format.",
            )
        )
    statuses = {item["status"] for item in results}
    status = next(
        (s for s in ("incompatible", "review") if s in statuses), "compatible"
    )
    print(json.dumps({"status": status, "findings": results, "fixturesPassed": passed}))
    return {"compatible": 0, "incompatible": 1, "review": 2}[status]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="mcpe-recipe compat")
    add_arguments(parser)
    raise SystemExit(run(parser.parse_args()))
