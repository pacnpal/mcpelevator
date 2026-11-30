"""2026-11-29 out-of-tree release qualification, using source snapshots."""

import io
import json
import os
import subprocess
import sys
import tarfile

import pytest
from app.config import get_settings
from app.main import app
from conftest import LOOPBACK
from fastapi.testclient import TestClient
from test_workflow_builder import SDK, approval, node, publish, stock_session

PRIOR = "c313bc4287e3a9e17947b58663f6fa0bbc8cf657"


@pytest.fixture(scope="module")
def authors(tmp_path_factory):
    root = tmp_path_factory.mktemp("contract-peers")
    # Historical SDK sources and author examples are archived together. Only the
    # install harness is shared, to run both offline builds on the chosen Python.
    archive = subprocess.check_output(
        ["git", "archive", PRIOR, "backend/sdk"], cwd=SDK.parents[1]
    )
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        files.extractall(root / "prior", filter="data")
    old = root / "prior/backend/sdk"
    installer = "tests/workflows/install.sh"
    (old / installer).write_bytes((SDK / installer).read_bytes())
    projects = {}
    for revision, source in [("prior", old), ("current", SDK)]:
        project = root / ("project-" + revision)
        project.mkdir()
        subprocess.run(
            ["bash", source / installer, project],
            check=True,
            env={
                **os.environ,
                "SDK_PYTHON": os.environ.get("SDK_PYTHON", sys.executable),
            },
        )
        projects[revision] = source, project
    return projects


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    monkeypatch.setattr("app.db._engine", None)
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    with TestClient(app, headers=LOOPBACK) as client:
        yield client


@pytest.fixture
def pack(authors, tmp_path, gateway):
    def install(example, revision, language, *, author=None, change=None):
        sdk, root = authors[revision]
        project = root / language
        example_dir = sdk / "examples" / example
        manifest = json.loads((example_dir / "manifest.json").read_text())
        if change:
            change(manifest)
        (project / "manifest.json").write_text(json.dumps(manifest))
        python = language == "python"
        entry = "plugin.py" if python else "plugin.mts"
        (project / entry).write_text(
            author if author is not None else (example_dir / entry).read_text()
        )
        cli = project / (
            "env/bin/mcpe-recipe" if python else "node_modules/.bin/mcpe-recipe"
        )
        target = tmp_path / "plugins" / manifest["id"] / (manifest["name"] + ".json")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as out:
            subprocess.run(
                [cli, "pack-blueprint", "manifest.json", entry],
                cwd=project,
                stdout=out,
                check=True,
            )
        approval(gateway, manifest["name"]).raise_for_status()

    return install


@pytest.mark.parametrize("builder", ["python", "typescript"])
async def test_archived_builder_accepts_additive_provider(gateway, pack, builder):
    def addition(manifest):
        manifest["contributes"].append({**manifest["contributes"][0], "id": "upper"})

    provider = "typescript" if builder == "python" else "python"
    extended = (
        'def invoke(step, inputs):\n    text = inputs["value"].strip()\n    return text.upper() if step.endswith("/upper") else inputs["prefix"] + text'
        if provider == "python"
        else 'function invoke(step, input) { const text = input.value.trim(); return step.endsWith("/upper") ? text.toUpperCase() : input.prefix + text; }'
    )
    pack("text-formatter", "current", provider, author=extended, change=addition)
    pack("workflow-builder", "prior", builder)
    [case] = json.loads(
        (SDK / "mcpe_recipe/compatibility/prior-consumer.json").read_text()
    )
    async with stock_session(
        publish(gateway, node(prefix=case["request"]["prefix"]))
    ) as client:
        result = await client.call_tool(
            "run_workflow", {"text": case["request"]["value"]}
        )
    assert not result.is_error and result.content[0].text == case["response"]


@pytest.mark.parametrize("builder", ["typescript", "python"])
async def test_current_consumer_uses_fallback_with_prior_provider(
    gateway, pack, builder
):
    provider = "typescript" if builder == "python" else "python"
    pack("text-formatter", "prior", provider)
    source = (
        SDK
        / "tests/compatibility/authors"
        / ("builder.py" if builder == "python" else "builder.mts")
    )
    pack(
        "workflow-builder",
        "current",
        builder,
        author=source.read_text(),
        change=lambda manifest: manifest["requests"].append(
            "workflow.invoke:org.words/upper"
        ),
    )
    # The author selects the fallback during preview, even when supplied a preference
    # for an extension that the independently installed older provider lacks.
    async with stock_session(
        publish(gateway, node(step="org.words/upper", prefix="Fallback "))
    ) as client:
        result = await client.call_tool("run_workflow", {"text": "  report "})
    assert not result.is_error and result.content[0].text == "Fallback report"


async def test_incompatible_worker_handshake_has_actionable_public_failure(
    gateway, pack
):
    # An intentionally incompatible peer only speaks blueprint/2. No handler
    # serves this handshake. The wire version string is never reflected.
    peer = """
import json, sys
hello = json.loads(sys.stdin.readline())
print(json.dumps({"jsonrpc":"2.0","id":hello["id"],"result":{"version":"blueprint/2"}}), flush=True)
sys.exit()
"""
    pack("text-formatter", "current", "python", author=peer)
    pack("workflow-builder", "prior", "typescript")
    async with stock_session(publish(gateway, node())) as client:
        result = await client.call_tool("run_workflow", {"text": "PRIVATE INPUT"})
    assert result.is_error
    assert result.content[0].text == (
        "org.words/formatters: workflow.step@1 org.words/format could not negotiate blueprint/1. "
        "Pack the provider with a compatible SDK."
    )


async def test_wrong_result_shape_identifies_provider_and_required_type(gateway, pack):
    pack(
        "text-formatter",
        "current",
        "typescript",
        author="function invoke() { return {private: 'PRIVATE RESULT'}; }",
    )
    pack("workflow-builder", "prior", "python")
    async with stock_session(publish(gateway, node())) as client:
        result = await client.call_tool("run_workflow", {"text": "PRIVATE INPUT"})
    assert result.is_error
    assert result.content[0].text == (
        "org.words/formatters: workflow.step@1 org.words/format returned an incompatible result. "
        "Return the declared portable string value."
    )


async def test_current_consumer_selects_available_optional_step(gateway, pack):
    def addition(manifest):
        manifest["contributes"].append({**manifest["contributes"][0], "id": "upper"})

    pack(
        "text-formatter",
        "current",
        "typescript",
        change=addition,
        author="""
function invoke(step, input) {
  return step === 'org.words/upper' ? input.value.trim().toUpperCase() : input.value.trim();
}
""",
    )
    pack(
        "workflow-builder",
        "current",
        "python",
        author=(SDK / "tests/compatibility/authors/builder.py").read_text(),
        change=lambda manifest: manifest["requests"].append(
            "workflow.invoke:org.words/upper"
        ),
    )
    async with stock_session(publish(gateway, node())) as client:
        result = await client.call_tool("run_workflow", {"text": " report "})
    assert result.content[0].text == "REPORT"


async def test_archived_worker_requires_negotiation_for_reviewed_configuration(
    gateway, pack, tmp_path
):
    from test_author_contracts import DESK, preview_desk, published

    manifest = json.loads((SDK / "examples/headline-style/manifest.json").read_text())
    owner = tmp_path / "plugins/org.editors"
    owner.mkdir(parents=True)
    (owner / "headlines.json").write_bytes(
        (SDK / "examples/headline-contract/manifest.json").read_bytes()
    )
    approval(gateway, "headlines").raise_for_status()
    pack(
        "text-formatter",
        "prior",
        "typescript",
        change=lambda prior: prior.update(manifest),
        author="function invoke(step, input) { return input.headline.trim(); }",
    )
    pack("headline-desk", "current", "python")
    plan = preview_desk(gateway).raise_for_status().json()
    async with stock_session(published(gateway, plan)) as client:
        result = await client.call_tool("run_workflow", {"text": " old worker "})
    assert not result.is_error and result.content[0].text == "old worker"

    row = {
        "id": "test",
        "step": "org.news/sentence",
        "source": "",
        "prefix": "",
        "config": {"edition": "Late"},
    }
    response = gateway.post(
        DESK + "/preview", json={"input": {"title": "Late", "nodes": [row]}}
    )
    assert response.status_code == 409 and "org.news/sentence" in response.text
    assert "configuration" in response.text
