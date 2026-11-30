"""An editable citation binds the published comparison to native Notebook Studio cells."""

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import pytest
import test_playground_procedure as procedure
import test_published_notebook_comparison as comparisons
import test_workflow_builder as workflows

projects = workflows.projects
mount = workflows.mount
gateway = workflows.gateway
installed = procedure.installed
lab_pack = comparisons.lab_pack
owners = procedure.owners

SDK = Path(__file__).parents[1] / "sdk"
DOCUMENT = "research.ipynb"
KERNEL = "kernel-1"
PAIR = ("run-a", "run-b")


def selection(lab):
    return {
        "title": lab + " Procedure",
        "steps": [{"step": "org.words/format"}],
        "comparison": [
            {
                "notebook": DOCUMENT,
                "execution_target": KERNEL,
                "first_cell": PAIR[0],
                "second_cell": PAIR[1],
                "step": "org.lab/compare-ms",
            }
        ],
    }


def test_owner_reviews_native_notebook_and_kernel_in_published_selection(
    gateway, lab_pack
):
    target = procedure.project(gateway)
    result = gateway.post(
        procedure.API + "/preview", json={"target": target, "input": selection("North")}
    )
    assert result.status_code == 200, result.text
    assert result.json()["procedure"]["comparison"]["execution_target"] == "kernel-1"


def seed_native(data, target, first="Run A: 450 ms"):
    workspace = data / "workspaces" / procedure.PROVIDER / target / "0"
    workspace.mkdir(parents=True)
    path = workspace / "notebook.sqlite"
    with sqlite3.connect(path) as editor:
        editor.executescript(
            (SDK / "examples/notebook-studio/workspace.sql").read_text()
        )
        editor.execute("INSERT INTO documents VALUES (?, ?, 1, 1)", (DOCUMENT, KERNEL))
        editor.executemany(
            "INSERT INTO cells VALUES (?, ?, ?, ?)",
            [
                (DOCUMENT, PAIR[0], "rev-a", first),
                (DOCUMENT, PAIR[1], "rev-b", "Run B: 0.2 s"),
            ],
        )
    return path


@pytest.fixture
def native_publication(gateway, lab_pack, tmp_path):
    target = procedure.project(gateway)
    path = seed_native(tmp_path, target)
    plan = gateway.post(
        procedure.API + "/preview", json={"target": target, "input": selection("North")}
    )
    server = procedure.commit(gateway, plan.raise_for_status().json())
    detail = gateway.get("/api/servers/" + server["id"]).raise_for_status().json()
    return detail, path


async def test_published_step_reads_two_runs_from_the_bound_native_document(
    native_publication,
):
    server, _ = native_publication
    async with workflows.stock_session(server) as client:
        finding = await client.call_tool("compare_runs", {"units": "ms"})
        assert not finding.is_error, finding.content
        assert finding.structured_content["delta"] == 250


async def cited(client):
    result = await client.call_tool("compare_runs", {"units": "ms"})
    assert not result.is_error, result.content
    uri = next(
        entry.uri
        for entry in result.content
        if getattr(entry, "mime_type", None) == "application/json"
    )
    (resource,) = (await client.read_resource(uri)).contents
    return result.structured_content, uri, json.loads(resource.text)["cells"]


async def test_citation_identifies_the_protected_native_cell(native_publication):
    server, _ = native_publication
    async with workflows.stock_session(server) as client:
        _, _, cells = await cited(client)
    assert cells[0] == {
        "id": PAIR[0],
        "source": "Run A: 450 ms",
        "revision": "rev-a",
        "target": {"document": DOCUMENT, "execution_target": KERNEL, "cell": PAIR[0]},
    }


@dataclass
class PublishedNotebook:
    owner: dict
    workspace: str
    database: Path
    server: dict


async def publish_native(http, data, lab, owner, first):
    async def post(url, body):
        return (
            (await http.post(url, headers=owner, json=body)).raise_for_status().json()
        )

    target = await post(
        "/api/servers",
        {
            "name": lab,
            "runner": "remote",
            "command": "http://127.0.0.1:9/mcp",
        },
    )
    path = seed_native(data, target["id"], first)
    preview = await post(
        procedure.API + "/preview", {"target": target["id"], "input": selection(lab)}
    )
    receipt = await post(
        procedure.API + "/commit", {"preview_id": preview["preview_id"]}
    )
    detail = await http.get("/api/servers/" + receipt["id"], headers=owner)
    return PublishedNotebook(
        owner, target["id"], path, detail.raise_for_status().json()
    )


async def exercise_cited_edit(http, north, south, edited, sibling):
    from mcp.shared.exceptions import MCPError

    original, old_link, pair = await cited(north)
    other = await cited(south)
    assert original["delta"] == 250 and other[0]["delta"] == 600
    assert original["notebook"] == other[0]["notebook"] == DOCUMENT
    assert original["cells"] == other[0]["cells"] == list(PAIR)
    assert pair[0]["target"] == other[2][0]["target"]

    prepared = await north.call_tool(
        "prepare_replacement",
        {
            **pair[0]["target"],
            "text": "  Run A: 650 ms  ",
        },
    )
    assert not prepared.is_error, prepared.content
    request = prepared.structured_content
    assert (
        await http.post(
            request["review_path"], headers=sibling.owner, json=request["edit"]
        )
    ).status_code == 404

    async def preview():
        response = await http.post(
            request["review_path"], headers=edited.owner, json=request["edit"]
        )
        plan = response.raise_for_status().json()
        assert plan["status"] == "preview" and plan["target"] == pair[0]["target"]
        return plan

    async def apply(plan):
        prefix = (
            f"/api/blueprints/{procedure.PROVIDER}/servers/{edited.workspace}/changes"
        )
        response = await http.post(
            f"{prefix}/{plan['operation_id']}/apply", headers=edited.owner
        )
        return response.raise_for_status().json()

    stale = await preview()
    assert (stale["before"], stale["expected_revision"]) == (
        pair[0]["source"],
        pair[0]["revision"],
    )
    with sqlite3.connect(edited.database) as editor:
        editor.execute(
            "UPDATE cells SET source=?, revision=? WHERE document=? AND id=?",
            ("Run A: 550 ms", "human-2", DOCUMENT, PAIR[0]),
        )
        # Count all subsequent native writes, including any stale or retried update.
        editor.executescript("""
            CREATE TABLE observed_writes (document TEXT, cell TEXT, revision TEXT);
            CREATE TRIGGER observe_write AFTER UPDATE ON cells BEGIN
                INSERT INTO observed_writes VALUES (NEW.document, NEW.id, NEW.revision);
            END;
        """)
    assert await apply(stale) == {"status": "conflict"}
    fresh = await preview()
    assert (fresh["before"], fresh["expected_revision"]) == ("Run A: 550 ms", "human-2")
    receipt = await apply(fresh)
    assert receipt["status"] == "applied" and receipt["revision"] != "human-2"
    assert await apply(fresh) == receipt
    with sqlite3.connect(edited.database) as editor:
        assert editor.execute("SELECT * FROM observed_writes").fetchall() == [
            (DOCUMENT, PAIR[0], receipt["revision"])
        ]
        assert editor.execute(
            "SELECT revision FROM edit_receipts WHERE operation_id=?",
            (fresh["operation_id"],),
        ).fetchone() == (receipt["revision"],)

    changed, new_link, updated = await cited(north)
    assert changed["delta"] == 450 and changed["revision"] != original["revision"]
    assert new_link != old_link
    assert updated[0] == {
        **pair[0],
        "source": "Run A: 650 ms",
        "revision": receipt["revision"],
    }
    assert updated[1] == pair[1]
    with pytest.raises(MCPError, match="Notebook revision unavailable"):
        await north.read_resource(old_link)
    assert await cited(south) == other
    print(
        f"Notebook Studio SQLite {DOCUMENT}/{KERNEL}/{PAIR[0]}: "
        f"{original['delta']} -> {changed['delta']} ms; stale conflict, "
        f"one native write, retry receipt {receipt['revision']}; South {other[0]['delta']} ms"
    )


async def test_two_owners_edit_the_cited_native_cell_over_http(tmp_path, monkeypatch):
    import os
    import secrets
    from contextlib import AsyncExitStack
    from importlib import import_module

    import httpx

    monkeypatch.syspath_prepend(str(SDK.parents[1] / "scripts"))
    host = import_module("qualify-two-labs")
    labs = import_module("published_lab_qualification")
    data = tmp_path / "gateway"
    admin = secrets.token_urlsafe(32)
    env = {
        **os.environ,
        "MCPE_DATA_DIR": str(data),
        "MCPE_ADMIN_TOKEN": admin,
        "MCPE_CONTROL_MCP": "false",
        "MCPE_CATALOG_MIRROR": "false",
        "MCPE_IDLE_TIMEOUT_S": "0",
    }
    with host.run_gateway(SDK.parent, env, 0) as (base, process):
        await host.wait_http(base + "/api/health", process)
        async with (
            httpx.AsyncClient(
                base_url=base, headers=labs.bearer(admin), timeout=45, trust_env=False
            ) as http,
            AsyncExitStack() as sessions,
        ):
            await labs.request(
                http,
                "PATCH",
                "/api/settings",
                json={
                    "control_plane_auth": "always",
                    "default_auth_provider": "bearer",
                },
            )
            await labs.install_examples(http, tmp_path, data)

            async def open_lab(lab, first):
                owner = await labs.owner(http, lab)
                notebook = await publish_native(http, data, lab, owner, first)
                server = await labs.enable(http, owner, notebook.server)
                token = await labs.token(http, server["id"], owner)
                client, _ = await sessions.enter_async_context(
                    labs.stock(base, f"/s/{server['slug']}/mcp", token)
                )
                return notebook, client

            edited, north = await open_lab("North", "Run A: 450 ms")
            sibling, south = await open_lab("South", "Run A: 800 ms")
            await exercise_cited_edit(http, north, south, edited, sibling)


async def test_protected_review_and_native_citation_over_stdio(
    gateway, lab_pack, owners, tmp_path
):
    import httpx

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=workflows.app), base_url="http://127.0.0.1"
    ) as http:
        edited = await publish_native(
            http, tmp_path, "North", owners[0], "Run A: 450 ms"
        )
        sibling = await publish_native(
            http, tmp_path, "South", owners[1], "Run A: 800 ms"
        )
        async with (
            workflows.stock_session(edited.server) as north,
            workflows.stock_session(sibling.server) as south,
        ):
            await exercise_cited_edit(http, north, south, edited, sibling)
