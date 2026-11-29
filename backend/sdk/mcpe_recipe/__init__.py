"""The static recipe contract, used by the offline SDK and the host."""

import json
import re
from importlib.resources import files

CONTRACT = json.loads(
    files(__package__).joinpath("contract.json").read_text(encoding="utf-8")
)


def validate(recipe: dict) -> dict[str, str]:
    fields = CONTRACT["properties"]
    if not isinstance(recipe, dict) or recipe.keys() != fields.keys():
        raise ValueError("Expected fields: " + ", ".join(fields))
    for key, rule in fields.items():
        value = recipe[key]
        if not isinstance(value, str) or (
            "maxLength" in rule and len(value) > rule["maxLength"]
        ):
            raise ValueError(f"Invalid {key}")
        if "const" in rule and value != rule["const"]:
            raise ValueError(f"Unsupported {key}")
        if "pattern" in rule and not re.fullmatch(rule["pattern"], value):
            raise ValueError(f"Invalid {key}")
    if recipe["urlField"] == recipe["credentialField"]:
        raise ValueError("Output field names must be distinct")
    return recipe


def manifest(recipe: dict) -> dict:
    validate(recipe)
    return {
        **CONTRACT["bundle"],
        "id": recipe["namespace"],
        "version": recipe["version"],
        "contributes": [
            {
                "point": recipe["kind"],
                "id": recipe["name"],
                "urlField": recipe["urlField"],
                "credentialField": recipe["credentialField"],
            }
        ],
    }


def unpack(document: dict) -> dict[str, str]:
    """Accept only the supported static format, including its exact grants."""
    try:
        (contribution,) = document["contributes"]
        recipe = {
            "kind": contribution["point"],
            "namespace": document["id"],
            "name": contribution["id"],
            "version": document["version"],
            "urlField": contribution["urlField"],
            "credentialField": contribution["credentialField"],
        }
        if type(document["manifestVersion"]) is int and document == manifest(recipe):
            return recipe
    except (TypeError, KeyError, ValueError):
        pass
    raise ValueError("Unsupported static recipe manifest")
