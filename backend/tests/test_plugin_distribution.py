"""Exercise release acquisition at the HTTP boundary using immutable GitHub fixtures."""

import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest
from app.config import get_settings
from app.main import create_app
from app.plugins import registry_routes
from app.plugins.distribution import Index, Listing, PublisherClaim, inspect_package
from app.plugins.github import COMMUNITY, COMMUNITY_IDS, coordinates
from conftest import LOOPBACK, create_server
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from test_blueprints import PREVIEW, author
from test_contributed_tool_policy import bridge_for
from test_ownership import _setup
from test_plugin_recovery import isolated
from test_static_recipes import MANIFEST

__all__ = ["isolated"]

API = "/api/settings/plugins"
PUBLISHER = "sample/packages"
SECOND = "example/directory"


class Releases:
    def __init__(self):
        self.assets = {}
        self.index = []
        self.owner_id = 12
        self.registry_id = 43
        self.online = True
        self.commit = "a" * 40
        self.corrupt = False
        self.downloads = 0
        self.manifests = {}

    def publish(self, doc, *, scoped=False):
        data = json.dumps(doc).encode()
        tag = "v" + doc["version"]
        _, info = inspect_package(data)
        if scoped:
            tag = info.id.split("/")[1] + "-" + tag
        asset_id = 100 + len(self.assets)
        listing = Listing(
            **info.model_dump(),
            repository=PUBLISHER,
            owner_id=self.owner_id,
            repository_id=22,
            commit="b" * 40,
            tag=tag,
            release_id=asset_id + 100,
            asset_name="plugin.mcpe.json",
            asset_id=asset_id,
            size=len(data),
            digest=hashlib.sha256(data).hexdigest(),
            summary="Publisher fixture",
            license="MIT",
            support="https://github.com/sample/packages/issues",
            reviewed_by="registry maintainers",
            status="listed",
        )
        asset = {
            "id": asset_id,
            "size": len(data),
            "name": "plugin.mcpe.json",
            "state": "uploaded",
            "digest": "sha256:" + listing.digest,
        }
        release = {
            "id": listing.release_id,
            "immutable": True,
            "draft": False,
            "tag_name": tag,
            "assets": [asset],
        }
        if scoped:
            namespace, name = info.id.split("/")
            self.manifests["extensions/" + name + "/info.yml"] = json.dumps(
                dict(namespace=namespace, name=name, version=info.version, summary="Fixture",
                     license="MIT", support="https://example.com", manifest={})
            ).encode()
        self.assets[tag] = release, data
        self.index.append(listing.model_dump())
        return listing

    def respond(self, request):
        assert request.url.host == "api.github.com"
        if not self.online:
            raise httpx.ConnectError("offline")
        _, _, owner, repo, *rest = request.url.path.split("/")
        name, suffix = owner + "/" + repo, "/".join(rest)
        if not suffix:
            owner_id, repo_id = (
                (self.owner_id, 22) if name == PUBLISHER else (30, self.registry_id)
            )
            if name == COMMUNITY:
                owner_id, repo_id = COMMUNITY_IDS
            obj = {
                "owner": {"id": owner_id},
                "id": repo_id,
                "private": False,
                "full_name": name,
                "default_branch": "main",
            }
        elif suffix == "branches/main":
            obj = {"commit": {"sha": self.commit}}
        elif suffix.startswith("git/trees/"):
            obj = {"truncated": False, "tree": [
                {"path": p, "mode": "100644", "type": "blob", "size": len(d),
                 "sha": hashlib.sha1(d).hexdigest()} for p, d in self.manifests.items()
            ]}
        elif suffix.startswith("git/blobs/"):
            return httpx.Response(200, content=next(d for d in self.manifests.values()
                                                    if suffix.endswith(hashlib.sha1(d).hexdigest())))
        elif suffix == "contents/v1/index.json":
            assert request.url.params["ref"] == self.commit
            obj = {"schema_version": 1, "entries": self.index}
        elif suffix.startswith("git/ref/tags/"):
            obj = {"object": {"type": "commit", "sha": "b" * 40}}
        elif suffix.startswith("releases/tags/"):
            tag = suffix.split("/")[-1]
            if tag not in self.assets:
                return httpx.Response(404)
            obj = self.assets[tag][0]
        elif suffix.startswith("releases/assets/"):
            self.downloads += 1
            assert request.headers["accept"] == "application/octet-stream"
            data = next(
                data
                for release, data in self.assets.values()
                if release["assets"][0]["id"] == int(rest[-1])
            )
            return httpx.Response(
                200, content=b"x" + data[1:] if self.corrupt else data
            )
        else:
            assert suffix == "releases"
            obj = [release for release, _ in self.assets.values()]
        return httpx.Response(200, json=obj)


@pytest.fixture
def github(monkeypatch):
    upstream = Releases()
    transport = httpx.MockTransport(upstream.respond)
    monkeypatch.setattr(
        registry_routes,
        "httpx",
        SimpleNamespace(
            Client=lambda **_: httpx.Client(transport=transport),
            HTTPError=httpx.HTTPError,
        ),
    )
    return upstream


def stage(client, release, source=None):
    body = {"url": PUBLISHER, "tag": release.tag}
    if source:
        body.update(registry=source, id=release.id, digest=release.digest)
    return client.post(API + "/stage", json=body)


def state(client):
    return client.get(API + "/recovery").raise_for_status().json()["managed"][0]


def approve(client, release, **overrides):
    pin = {
        "digest": release.digest,
        "grants": release.grants,
        "revision": state(client)["revision"],
    }
    return client.put(f"{API}/{release.id}/approval", json={**pin, **overrides})


@pytest.mark.parametrize("source", [COMMUNITY, SECOND, None])
def test_same_exact_bytes_require_local_approval_from_any_source(
    isolated, github, source
):
    release = github.publish(MANIFEST)
    with TestClient(create_app(), headers=LOOPBACK) as client:
        if source == SECOND:
            client.post(API + "/registries", json={"url": SECOND}).raise_for_status()
        stage(client, release, source).raise_for_status()
        item = state(client)
        assert item["selected"] is None and item["staged"] == release.digest
        origin = item["releases"][release.digest]["sources"][source or "direct"]
        assert origin["reviewed_by"] == ("registry maintainers" if source else None)
        sid = create_server(client, name="Client target")["id"]
        path = f"{API}/recipes?target={sid}"
        assert client.get(path).json() == []
        assert approve(client, release, grants=[]).status_code == 409
        approve(client, release).raise_for_status()
        assert client.get(path).json()[0]["id"] == release.id
        if source:
            stage(client, release).raise_for_status()
            assert set(state(client)["releases"][release.digest]["sources"]) == {
                source,
                "direct",
            }
        client.delete(f"{API}/{release.id}/approval").raise_for_status()
        assert client.get(path).json() == []
        client.delete(
            f"{API}/{release.id}/managed",
            params={"revision": state(client)["revision"]},
        ).raise_for_status()
        assert not client.get(API + "/recovery").json()["managed"]


def test_upgrade_stays_staged_and_rollback_rechecks_local_bytes(isolated, github):
    doc = {
        "id": "org.example",
        "name": "handbook",
        "manifestVersion": 1,
        "hostApi": "^1.0.0",
        "version": "1.0.0",
        "requests": ["server.name"],
        "requires": {},
        "worker": {"runtime": "python", "source": author()},
        "contributes": [
            {
                "point": "server.blueprint@1",
                "id": "studio",
                "inputSchema": {
                    "type": "object",
                    "properties": {"title": {"type": "string"}},
                    "required": ["title"],
                },
            }
        ],
    }
    v1 = github.publish(doc)
    v2 = github.publish(
        {**doc, "version": "2.0.0", "requests": ["server.name", "server.publish"]}
    )
    v3 = github.publish(
        {**doc, "version": "3.0.0", "requires": {"lab/missing": "1.0.0"}}
    )
    with TestClient(create_app(), headers=LOOPBACK) as client:
        stage(client, v1).raise_for_status()
        approve(client, v1).raise_for_status()
        client.post(PREVIEW, json={"input": {"title": "Sandbox"}}).raise_for_status()
        old_revision = state(client)["revision"]
        stage(client, v2).raise_for_status()
        assert client.get(API).json()[0]["digest"] == v1.digest
        assert approve(client, v2, revision=old_revision).status_code == 409
        assert approve(client, v2, grants=v1.grants).status_code == 409
        github.corrupt = True
        assert stage(client, v2).status_code == 422
        github.corrupt = False
        github.owner_id += 1
        assert stage(client, v2).status_code == 409
        github.owner_id -= 1
        assert state(client)["selected"] == v1.digest
    with TestClient(create_app(), headers=LOOPBACK) as client:
        assert state(client)["selected"] == v1.digest
        assert state(client)["releases"][v2.digest]["runtime"] == "python"
        approve(client, v2).raise_for_status()
        stage(client, v3).raise_for_status()
        assert approve(client, v3).status_code == 409
        github.online = False
        approve(client, v1).raise_for_status()
        assert client.get(API).json()[0]["digest"] == v1.digest
        path = isolated / "plugin-revisions" / v2.digest / (v2.id + ".json")
        path.write_bytes(b"{}")
        assert approve(client, v2).status_code == 409
        assert state(client)["selected"] == v1.digest
        mounted = isolated / "plugins" / (v1.id + ".json")
        mounted.parent.mkdir(parents=True)
        mounted.write_bytes(github.assets[v1.tag][1])
        assert approve(client, v1).status_code == 409
        assert state(client)["mount_conflict"]
        assert client.get(API).json()[0]["digest"] == v1.digest


def test_withdrawal_and_offline_boot_preserve_required_policy(
    isolated, github, monkeypatch
):
    row = github.publish(
        {
            "id": "org.example",
            "name": "workspace",
            "manifestVersion": 1,
            "hostApi": "^1.0.0",
            "version": "1.0.0",
            "requests": [],
            "requires": {},
            "contributes": [
                {"id": "review", "point": "tool.policy@1", "deny": ["write"]}
            ],
        }
    )
    with TestClient(create_app(), headers=LOOPBACK) as client:
        client.post(API + "/registries", json={"url": SECOND}).raise_for_status()
        stage(client, row, SECOND).raise_for_status()
        approve(client, row).raise_for_status()
        server = create_server(client, name="Policy-bound")
        target = "/api/servers/" + server["id"]
        client.put(
            target + "/tool-policies", json={"policies": ["org.example/review"]}
        ).raise_for_status()
        with bridge_for(target, []) as bridge:
            assert set(
                bridge.get("/rest/openapi.json").raise_for_status().json()["paths"]
            ) == {"/rest/ping"}
        github.registry_id += 1
        assert (
            client.post(API + "/registry/refresh", json={"url": SECOND}).status_code
            == 422
        )
        github.registry_id -= 1
        github.index[0].update(
            status="withdrawn",
            reason="Advisory",
            advisory="https://example.org/advisory",
        )
        github.commit = "c" * 40
        client.post(API + "/registry/refresh", json={"url": SECOND}).raise_for_status()
        github.online = False
        assert stage(client, row, SECOND).status_code == 502
        assert (
            client.get(API + "/registry", params={"registry": SECOND}).json()[
                "entries"
            ][0]["status"]
            == "withdrawn"
        )
        client.delete(API + "/registry", params={"registry": SECOND}).raise_for_status()
        assert approve(client, row).status_code == 409
    monkeypatch.setattr(get_settings(), "plugin_recovery", True)
    with TestClient(create_app(), headers=LOOPBACK) as client:
        report = client.get(API + "/recovery").json()
        assert report["managed"][0]["selected"] == row.digest
        assert report["withdrawals"][row.digest]["reason"] == "Advisory"
        assert report["packages"][0]["servers"][0]["id"] == server["id"]
        assert (
            client.delete(
                f"{API}/{row.id}/managed",
                params={"revision": state(client)["revision"]},
            ).status_code
            == 409
        )
        with bridge_for(target, []) as bridge:
            assert bridge.get("/rest/openapi.json").status_code == 503
        assert stage(client, row).status_code == 409


def test_stage_rejects_incompatible_contract_and_unlisted_bytes(isolated, github):
    row = github.publish(MANIFEST)
    with TestClient(create_app(), headers=LOOPBACK) as client:
        github.index[0]["grants"] = []
        assert stage(client, row, COMMUNITY).status_code == 409
        release, _ = github.assets[row.tag]
        incompatible = json.dumps({**MANIFEST, "hostApi": "^99.0.0"}).encode()
        release["assets"][0].update(
            size=len(incompatible),
            digest="sha256:" + hashlib.sha256(incompatible).hexdigest(),
        )
        github.assets[row.tag] = release, incompatible
        assert stage(client, row).status_code == 422
        assert not client.get(API + "/recovery").json()["managed"]


def test_network_and_local_management_require_an_admin(isolated, github):
    release = github.publish(MANIFEST)
    with TestClient(create_app(), headers=LOOPBACK) as client:
        admin, member, _ = _setup(client)
        for method, path, body in [
            ("GET", "/registries", None),
            ("GET", "/recovery", None),
            ("GET", "/registry?registry=" + COMMUNITY, None),
            ("POST", "/registries", {"url": SECOND}),
            ("POST", "/registry/refresh", {"url": COMMUNITY}),
            ("POST", "/updates", {}),
            ("POST", "/github/resolve", {"url": PUBLISHER}),
            ("POST", "/stage", {"url": PUBLISHER, "tag": release.tag}),
            (
                "PUT",
                "/" + release.id + "/approval",
                {"digest": release.digest, "grants": release.grants},
            ),
            ("DELETE", "/" + release.id + "/managed?revision=1", None),
            ("DELETE", "/registry?registry=" + SECOND, None),
        ]:
            assert (
                client.request(
                    method, API + path, headers=member, json=body
                ).status_code
                == 403
            )
        assert not client.get(API + "/recovery", headers=admin).json()["managed"]


@pytest.mark.parametrize("source", [None, COMMUNITY, SECOND])
def test_check_for_updates_then_review_the_selected_version(isolated, github, source):
    current = github.publish(MANIFEST)
    with TestClient(create_app(), headers=LOOPBACK) as client:
        if source == SECOND:
            client.post(API + "/registries", json={"url": SECOND}).raise_for_status()
        stage(client, current, source).raise_for_status()
        approve(client, current).raise_for_status()
        assert (
            client.post(API + "/updates").json()["packages"][current.id]["options"]
            == []
        )
        newest = github.publish({**MANIFEST, "version": "2.10.0"})
        github.publish({**MANIFEST, "version": "2.9.0"})
        github.commit = "c" * 40
        before = github.downloads
        checked = client.post(API + "/updates").raise_for_status().json()
        assert checked["errors"] == {}
        options = checked["packages"][current.id]["options"]
        assert [option["tag"] for option in options] == ["v2.10.0", "v2.9.0"]
        assert options[0]["source"] == source
        assert github.downloads == before
        candidate = {
            "id": current.id,
            "registry": source,
            "url": PUBLISHER,
            "tag": newest.tag,
            "digest": newest.digest,
            "update_from": current.digest,
        }
        assert (
            client.post(
                API + "/stage", json={**candidate, "update_from": "f" * 64}
            ).status_code
            == 409
        )
        assert state(client)["staged"] is None
        client.post(API + "/stage", json=candidate).raise_for_status()
        assert state(client)["selected"] == current.digest
        approve(client, newest).raise_for_status()
        assert state(client)["selected"] == newest.digest
        assert (
            client.post(API + "/updates").json()["packages"][current.id]["options"]
            == []
        )


def test_direct_update_refuses_a_different_plugin_in_the_same_publisher_repo(
    isolated, github
):
    current = github.publish(MANIFEST)
    other = github.publish({**MANIFEST, "id": "org.other", "version": "9.0.0"})
    with TestClient(create_app(), headers=LOOPBACK) as client:
        stage(client, current).raise_for_status()
        approve(client, current).raise_for_status()
        candidate = {
            "url": PUBLISHER,
            "id": current.id,
            "update_from": current.digest,
            "digest": other.digest,
            "tag": other.tag,
        }
        assert client.post(API + "/stage", json=candidate).status_code == 409
        assert len(client.get(API + "/recovery").json()["managed"]) == 1
        github.owner_id += 1
        check = client.post(API + "/updates").json()
        assert check["errors"] and not check["packages"][current.id]["options"]
        github.online = False
        check = client.post(API + "/updates").json()
        assert check["errors"] and state(client)["selected"] == current.digest


def test_public_schemas_reject_unknown_mapping_keys():
    publisher = Draft202012Validator(PublisherClaim.model_json_schema())
    assert not publisher.is_valid(
        {
            "namespace": "io.github.example",
            "owner_id": 100,
            "packages": {"../escape": "wrong"},
        }
    )
    row = Releases().publish(MANIFEST).model_dump()
    row["dependencies"] = {"unqualified": "1.0.0"}
    assert not Draft202012Validator(Listing.model_json_schema()).is_valid(row)
    assert not Draft202012Validator(Index.model_json_schema()).is_valid(
        {"schema_version": 1, "entries": [row]}
    )


@pytest.mark.parametrize(
    "value",
    [
        "https://example.org/a/b",
        "https://github.com/org/..",
        "https://github.com/org/repo/releases/latest",
    ],
)
def test_public_coordinates_only(value):
    with pytest.raises(ValueError):
        coordinates(value)


def test_registry_managed_controller_uses_the_selected_release(isolated, github, monkeypatch):
    from app.plugins import controllers
    from app.plugins.controller_contract import Outcome
    from app.plugins.mount import blob_path
    from test_controller_contract import PACKAGE, RESULT

    release = github.publish({**PACKAGE, "worker": {"runtime": "python", "source": "pass"}})
    control = f"{API}/{release.id}/controller"
    calls = []

    async def dispatch(item, params):
        calls.append(item.digest)
        return Outcome.model_validate(RESULT)

    monkeypatch.setattr(controllers, "dispatch", dispatch)
    with TestClient(create_app(), headers=LOOPBACK) as client:
        stage(client, release, COMMUNITY).raise_for_status()
        assert client.get(control).status_code == 409
        approve(client, release).raise_for_status()
        assert client.get(control).raise_for_status().json()["form"]["id"] == "inventory"
        client.put(control, json={"hostname": "inventory.example", "config": {}, "targets": {}}).raise_for_status()
        assert client.post(control + "/sync", json={}).json()["status"] == "ready"
        assert calls and set(calls) == {release.digest}
        path = blob_path(get_settings().data_dir / "plugins", release.id, release.digest)
        original = path.read_bytes()
        path.write_bytes(original + b" ")
        assert client.get(control).status_code == 409
        path.write_bytes(original)
        client.delete(f"{API}/{release.id}/approval").raise_for_status()
        assert client.get(control).status_code == 409
        client.delete(f"{API}/{release.id}/managed", params={"revision": state(client)["revision"]}).raise_for_status()
        assert client.get("/api/settings", headers={"host": "inventory.example"}).status_code == 404


def test_shared_repository_scopes_versions_and_updates_by_plugin(isolated, github):
    from copy import deepcopy

    def recipe(name, version):
        doc = deepcopy(MANIFEST)
        doc["contributes"][0]["id"] = name
        doc["version"] = version
        return github.publish(doc, scoped=True)

    studio = recipe("studio", "1.0.0")
    console = recipe("studio-view", "1.0.0")
    with TestClient(create_app(), headers=LOOPBACK) as client:
        github.manifests["docs/sample/options.yml"] = b"sample: true"
        github.manifests["too/deep/example/extra.yml"] = b"manifest: {}"
        github.manifests["root.yml"] = b"manifest: {}"
        found = client.post(API + "/github/discover", json={"url": PUBLISHER}).raise_for_status().json()
        assert [(r["id"], r["digest"]) for r in found] == [
            (studio.id, studio.digest), (console.id, console.digest)]
        # Discover source-only plugins too, without offering to stage their bytes.
        extra = "extensions/next/my-release.yml"
        github.manifests[extra] = github.manifests["extensions/studio/info.yml"].replace(b'"studio"', b'"next"')
        found = client.post(API + "/github/discover", json={"url": PUBLISHER}).raise_for_status().json()
        assert next(row for row in found if row["path"] == extra)["digest"] is None
        github.manifests["extra/copy/info.yml"] = github.manifests.pop(extra).replace(b'"next"', b'"studio"')
        assert client.post(API + "/github/discover", json={"url": PUBLISHER}).status_code == 422
        del github.manifests["extra/copy/info.yml"]
        for row in (studio, console):
            url = f"https://github.com/{PUBLISHER}/releases/tag/{row.tag}"
            assert client.post(API + "/github/resolve", json={"url": url}).json() == [
                row.tag
            ]
            stage(client, row).raise_for_status()
            items = client.get(API + "/recovery").json()["managed"]
            item = next(i for i in items if i["id"] == row.id)
            assert item["staged"] == row.digest and item["selected"] is None
            client.put(
                API + "/" + row.id + "/approval",
                json={
                    "digest": row.digest,
                    "grants": row.grants,
                    "revision": item["revision"],
                },
            ).raise_for_status()
        latest = recipe("studio-view", "1.1.0")
        # An unpublished bump on the default branch must leave older releases installable.
        key = "extensions/studio-view/info.yml"
        github.manifests[key] = github.manifests[key].replace(b"1.1.0", b"1.2.0")
        choices = client.post(API + "/github/discover", json={"url": PUBLISHER}).raise_for_status().json()
        assert [(o["version"], o["digest"]) for o in choices if o["id"] == console.id] == [
            ("1.2.0", None), ("1.1.0", latest.digest), ("1.0.0", console.digest)]
        updates = client.post(API + "/updates").json()["packages"]
        assert updates[studio.id]["options"] == []
        assert [r["tag"] for r in updates[console.id]["options"]] == [latest.tag]
        # A publisher cannot label a console bundle as a studio update.
        wrong = "studio-v1.1.0"
        release, data = github.assets[latest.tag]
        github.assets[wrong] = {**release, "tag_name": wrong}, data
        assert (
            client.post(
                API + "/stage", json={"url": PUBLISHER, "tag": wrong}
            ).status_code
            == 422
        )
