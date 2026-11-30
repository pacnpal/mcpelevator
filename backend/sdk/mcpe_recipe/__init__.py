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
        if isinstance(recipe, dict):
            for key in CONTRACT["required"]:
                if key not in recipe:
                    raise ValueError(f"{key}: required")
            unexpected = next(key for key in recipe if key not in fields)
            raise ValueError(f"{unexpected}: unknown field")
        raise ValueError("Recipe must be a JSON object")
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
        raise ValueError("credentialField: must differ from urlField")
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
