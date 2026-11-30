"""Author checks from a wheel installed in an empty, offline project."""

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SDK = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def author_python(tmp_path_factory):
    project = tmp_path_factory.mktemp("installed-author")
    env = {**os.environ, "UV_CACHE_DIR": str(project / "cache")}

    def run(*args):
        subprocess.run(args, cwd=project, env=env, check=True)

    run("uv", "build", "--offline", "--wheel", SDK, "-o", "dist")
    run(
        "uv",
        "venv",
        "--offline",
        "--python",
        os.environ.get("SDK_PYTHON", sys.executable),
        "env",
    )
    python = project / "env/bin/python"
    run(
        "uv",
        "pip",
        "install",
        "--offline",
        "--python",
        python,
        next((project / "dist").glob("*.whl")),
    )
    return python


@pytest.fixture(scope="module")
def npm_cli(tmp_path_factory):
    project = tmp_path_factory.mktemp("installed-node-author")
    env = {**os.environ, "npm_config_cache": str(project / "cache")}
    subprocess.run(
        ["npm", "pack", "--offline", SDK, "--quiet"], cwd=project, env=env, check=True
    )
    subprocess.run(
        [
            "npm",
            "install",
            "--offline",
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
            next(project.glob("*.tgz")),
        ],
        cwd=project,
        env=env,
        check=True,
    )
    return project / "node_modules/.bin/mcpe-recipe"


@pytest.fixture(params=["wheel", "npm"])
def compare(request, tmp_path):
    command = (
        [request.getfixturevalue("author_python").with_name("mcpe-recipe"), "compat"]
        if request.param == "wheel"
        else [request.getfixturevalue("npm_cli"), "compat"]
    )

    def check(old, new, *, fixtures=None, reverse=False):
        args = list(command)
        for name, doc in [("baseline", old), ("candidate", new)]:
            path = tmp_path / (name + ".json")
            path.write_text(json.dumps(doc))
            args.append(path)
        if fixtures is not None:
            path = tmp_path / "fixtures.json"
            path.write_text(json.dumps(fixtures))
            args.extend(["--fixtures", path])
        if reverse:
            args.append("--reverse")
        r = subprocess.run(
            args, cwd=tmp_path, text=True, capture_output=True, check=False
        )
        assert r.stdout, r.stderr
        return r.returncode, json.loads(r.stdout)

    return check


def test_existing_recipe_descriptor_is_compatible_with_itself(compare):
    recipe = json.loads((SDK / "mcpe_recipe/contract.json").read_text())
    code, report = compare(recipe, recipe)
    assert (code, report["status"]) == (0, "compatible")


def descriptor():
    shape = {
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
        "additionalProperties": False,
    }
    return {
        "contract": "org.words/formatter@1",
        "methods": {
            "format": {"request": shape, "response": {"type": "string"}, "errors": []}
        },
    }


def test_old_consumer_can_keep_using_existing_method(compare):
    old = descriptor()
    new = copy.deepcopy(old)
    new["methods"]["uppercase"] = copy.deepcopy(new["methods"]["format"])
    code, report = compare(old, new)
    assert (code, report["status"], report["findings"][0]["field"]) == (
        0,
        "compatible",
        "uppercase",
    )


def test_new_required_input_names_method_and_field(compare):
    old = descriptor()
    new = copy.deepcopy(old)
    request = new["methods"]["format"]["request"]
    request["properties"]["locale"] = {"type": "string"}
    request["required"].append("locale")
    code, report = compare(old, new)
    assert (code, report["findings"][0]["field"]) == (1, "format.request.locale")


def test_optional_input_addition_and_reverse_negotiation(compare):
    old = descriptor()
    new = copy.deepcopy(old)
    new["methods"]["format"]["request"]["properties"]["locale"] = {"type": "string"}
    assert compare(old, new)[0] == 0
    code, report = compare(old, new, reverse=True)
    assert code == 1 and "negotiate" in report["findings"][0]["action"]


def test_breaking_response_type_is_reported_without_payload(compare):
    old = descriptor()
    new = copy.deepcopy(old)
    new["methods"]["format"]["response"] = {"type": "null"}
    code, report = compare(old, new)
    assert (code, report["findings"][0]["field"]) == (1, "format.response")


def test_schema_reference_requires_explicit_review(compare):
    old = descriptor()
    old["methods"]["format"]["response"] = {"$ref": "external.json"}
    code, report = compare(old, old)
    assert (code, report["findings"][0]["field"]) == (2, "format.response")


def test_omitting_default_differs_from_explicit_null_default(compare):
    old = descriptor()
    new = copy.deepcopy(old)
    new["methods"]["format"]["request"]["default"] = None
    assert compare(old, new)[0] == 2


def test_prior_request_fixture_can_omit_an_optional_value(compare):
    old = descriptor()
    old["methods"]["format"]["request"]["required"] = []
    code, report = compare(old, old, fixtures=[{"method": "format", "request": {}}])
    assert (code, report["fixturesPassed"]) == (0, 1)
    assert (
        compare(old, old, fixtures=[{"method": "format", "request": {"value": None}}])[
            0
        ]
        == 1
    )


def test_unsafe_fixture_integer_never_rounds_into_a_pass(compare):
    old = descriptor()
    old["methods"]["format"]["response"] = {"type": "integer"}
    code, report = compare(
        old, old, fixtures=[{"method": "format", "response": 9007199254740993}]
    )
    assert code == 1 and "9007199254740993" not in json.dumps(report)


def test_candidate_error_code_must_be_understood_by_prior_consumer(compare):
    old = descriptor()
    new = copy.deepcopy(old)
    new["methods"]["format"]["errors"] = [-32031]
    code, report = compare(old, new)
    assert (code, report["findings"][0]["field"]) == (1, "format.errors")


def test_unclassified_constraints_do_not_approve_a_changed_object(compare):
    old = descriptor()
    rule = old["methods"]["format"]["request"]
    rule["additionalProperties"] = {"type": "integer"}
    new = copy.deepcopy(old)
    del new["methods"]["format"]["request"]["properties"]["value"]
    assert compare(old, new)[0] == 2


def test_unrecognized_method_semantics_require_review(compare):
    old = descriptor()
    new = copy.deepcopy(old)
    new["methods"]["format"]["writes"] = True
    assert compare(old, new)[0] == 2


def test_replay_checks_declared_string_constraints(compare):
    old = descriptor()
    old["methods"]["format"]["response"]["maxLength"] = 3
    code, report = compare(
        old, old, fixtures=[{"method": "format", "response": "PRIVATE-FIXTURE"}]
    )
    assert code == 1 and "PRIVATE-FIXTURE" not in json.dumps(report)


def test_invalid_fixture_trace_never_counts_as_passing(compare):
    doc = descriptor()
    code, report = compare(
        doc, doc, fixtures=[{"method": "format", "unrecognized": "PRIVATE"}]
    )
    assert (code, report["fixturesPassed"]) == (2, 0)


def test_arbitrary_json_is_not_a_compatible_contract(compare):
    assert compare({"nonsense": True}, {"nonsense": True})[0] == 2


def test_core_pattern_change_reports_its_specific_field(compare):
    old = json.loads((SDK / "mcpe_recipe/contract.json").read_text())
    new = copy.deepcopy(old)
    new["properties"]["urlField"]["pattern"] = "^[a-z]+$"
    code, report = compare(old, new)
    assert (code, report["findings"][0]["field"]) == (2, "request.urlField")


def test_archived_formatter_trace_passes_the_additive_contract(compare):
    archive = SDK / "mcpe_recipe/compatibility"

    def read(name):
        return json.loads((archive / name).read_text())

    code, report = compare(
        read("formatter-v1.json"),
        read("formatter-additive.json"),
        fixtures=read("prior-consumer.json"),
    )
    assert (code, report["status"], report["fixturesPassed"]) == (0, "compatible", 1)


def test_added_default_needs_review_for_previously_omitted_input(compare):
    old = descriptor()
    new = copy.deepcopy(old)
    new["methods"]["format"]["request"]["properties"]["locale"] = {
        "type": "string",
        "default": "en",
    }
    code, report = compare(old, new)
    assert (code, report["findings"][0]["field"]) == (2, "format.request.locale")


def test_prior_consumer_accepts_new_response_field_only_when_open(compare):
    old = descriptor()
    old["methods"]["format"]["response"] = {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    }
    new = copy.deepcopy(old)
    new["methods"]["format"]["response"]["properties"]["units"] = {"type": "string"}
    sample = [{"method": "format", "response": {"text": "ready", "units": "seconds"}}]
    code, report = compare(old, new, fixtures=sample)
    assert (code, report["fixturesPassed"]) == (0, 1)
    old["methods"]["format"]["response"]["additionalProperties"] = False
    assert compare(old, new, fixtures=sample)[0] == 1


@pytest.mark.parametrize("language", ["wheel", "npm"])
def test_author_can_replay_the_shipped_baseline_after_offline_install(
    request, language, tmp_path
):
    if language == "wheel":
        python = request.getfixturevalue("author_python")
        package = subprocess.check_output(
            [
                python,
                "-I",
                "-c",
                "from importlib.resources import files; print(files('mcpe_recipe'))",
            ],
            text=True,
        ).strip()
        command = python.with_name("mcpe-recipe")
        archive = Path(package) / "compatibility"
    else:
        command = request.getfixturevalue("npm_cli")
        archive = command.resolve().parent / "mcpe_recipe/compatibility"
    result = subprocess.run(
        [
            command,
            "compat",
            archive / "formatter-v1.json",
            archive / "formatter-additive.json",
            "--fixtures",
            archive / "prior-consumer.json",
        ],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout
    assert json.loads(result.stdout)["fixturesPassed"] == 1


def test_unrecognized_dialect_cannot_approve_a_shape_change(compare):
    old = descriptor()
    schema = old["methods"]["format"]["request"]
    schema["$schema"] = "urn:example:unrecognized-dialect"
    new = copy.deepcopy(old)
    new["methods"]["format"]["request"]["properties"]["note"] = {"type": "string"}
    assert compare(old, new)[0] == 2


def test_missing_method_keeps_its_breaking_verdict_during_replay(compare):
    old = descriptor()
    new = copy.deepcopy(old)
    new["methods"] = {"replace": new["methods"]["format"]}
    code, report = compare(
        old, new, fixtures=[{"method": "format", "response": "private"}]
    )
    assert code == 1 and report["fixturesPassed"] == 0
    assert any(
        f["field"] == "format" and f["status"] == "incompatible"
        for f in report["findings"]
    )


def test_npm_author_can_discover_compat_flags(npm_cli, tmp_path):
    result = subprocess.run(
        [npm_cli, "compat", "--help"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )
    assert (
        result.returncode == 0
        and "--fixtures" in result.stdout
        and "--reverse" in result.stdout
    )
