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
        self.folder_index = None
        self.source_commits = None
        self.published_index = None
        self.trees = {}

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
            self.manifests[name + "/info.yml"] = json.dumps(
                dict(namespace=namespace, name=name, version=info.version, summary="Fixture",
                     license="MIT", support="https://example.com", manifest={})
            ).encode()
        self.assets[tag] = release, data
        self.index.append(listing.model_dump())
        return listing

    def respond(self, request):
        if request.url.host == "mcpelevator.github.io":
            assert request.url.path == "/plugin-registry/v3/index.json"
            return httpx.Response(200, json=self.published_index)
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
            ref = rest[-1]
            files = self.manifests if ref == "HEAD" else self.trees[ref]
            obj = {"truncated": False, "tree": [
                {"path": p, "mode": "100644", "type": "blob", "size": len(d),
                 "sha": hashlib.sha1(d).hexdigest()} for p, d in files.items()
            ]}
        elif suffix.startswith("git/blobs/"):
            return httpx.Response(200, content=next(d for files in (self.manifests, *self.trees.values()) for d in files.values()
                                                    if suffix.endswith(hashlib.sha1(d).hexdigest())))
        elif suffix == "contents/trusted-repositories.json":
            assert request.url.params["ref"] == self.commit
            if self.published_index is None:
                return httpx.Response(404)
            obj = {"repositories": []}
        elif suffix == "contents/v2/index.json":
            if self.folder_index is None:
                return httpx.Response(404)
            obj = {"schema_version": 2, "entries": self.folder_index}
        elif suffix == "contents/v2/sources.json":
            assert request.url.params["ref"] == self.commit
            if self.source_commits is None:
                return httpx.Response(404)
            obj = self.source_commits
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
        # A scoped tag whose plugin name starts with v belongs to a different plugin.
        metadata, data = github.assets[newest.tag]
        github.assets["vault-v9.0.0"] = {**metadata, "tag_name":"vault-v9.0.0"}, data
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


def test_yaml_repository_discovery_staging_updates_and_registry_review(isolated, github):
    def publish(name, version):
        doc = dict(namespace="org.example", name=name, version=version, summary="Client example",
                   license="MIT", support="https://example.org/issues",
                   manifest={"kind":"client.recipe@1", "urlField":"url", "credentialField":"token"})
        github.manifests[name+"/plugin.yml"] = json.dumps(doc).encode()

    publish("studio", "1.0.0")
    publish("console", "1.0.0")
    github.manifests["console/Plugin.YaML"] = github.manifests.pop("console/plugin.yml")
    github.manifests["docs/options.yml"] = b"example: true"
    github.manifests["deep/folder/ignored.yml"] = b"name: ignored"
    with TestClient(create_app(), headers=LOOPBACK) as client:
        def discover():
            return client.post(API+"/github/discover", json={"url":PUBLISHER}).raise_for_status().json()
        choices = discover()
        assert {o["id"] for o in choices} == {"org.example/studio", "org.example/console"}
        studio = next(o for o in choices if o["id"] == "org.example/studio")
        body = {k:studio[k] for k in ("id","version","digest")} | {"url":PUBLISHER}
        client.post(API+"/stage", json=body).raise_for_status()
        assert state(client)["selected"] is None
        listing = {k:v for k,v in studio.items() if k != "name"}
        github.folder_index = [{**listing, "status":"listed", "reviewed_by":"Community maintainers"}]
        client.post(API+"/stage",json={**body,"registry":COMMUNITY}).raise_for_status()
        row = state(client)
        assert set(row["releases"][studio["digest"]]["sources"]) == {"direct", COMMUNITY}
        assert row["selected"] is None
        approve(client, SimpleNamespace(**studio)).raise_for_status()
        changed = json.loads(github.manifests["studio/plugin.yml"])
        changed["manifest"]["urlField"] = "uri"
        github.manifests["studio/plugin.yml"] = json.dumps(changed).encode()
        assert client.post(API + "/stage", json={**body, "registry": COMMUNITY}).status_code == 409
        changed_digest = next(o["digest"] for o in discover() if o["id"] == studio["id"])
        assert changed_digest != studio["digest"]
        assert client.post(API + "/stage", json={**body, "digest": changed_digest}).status_code == 409
        assert state(client)["selected"] == studio["digest"]
        publish("studio","1.1.0")
        options = client.post(API+"/updates").raise_for_status().json()["packages"][studio["id"]]["options"]
        assert len(options) == 1 and options[0]["version"] == "1.1.0"
        assert client.post(API+"/stage",json={**body,"registry":COMMUNITY}).status_code == 409
        next_version = {k:options[0][k] for k in ("version","digest")}
        client.post(API+"/stage", json={**body, **next_version, "update_from":studio["digest"]}).raise_for_status()
        assert state(client)["selected"] == studio["digest"] and state(client)["staged"] == next_version["digest"]
        github.manifests["copy/info.yml"] = github.manifests["studio/plugin.yml"]
        assert client.post(API+"/github/discover",json={"url":PUBLISHER}).status_code == 422
        assert not github.assets
        updated = SimpleNamespace(**{**studio, **next_version})
        approve(client, updated).raise_for_status()
        assert state(client)["selected"] == updated.digest
        github.online = False
    with TestClient(create_app(), headers=LOOPBACK) as offline:
        assert state(offline)["selected"] == updated.digest
        approve(offline, SimpleNamespace(**studio)).raise_for_status()
        assert state(offline)["selected"] == studio["digest"]


def test_reviewed_version_stages_after_publisher_changes(isolated, github):
    descriptor = dict(namespace="org.example", name="studio", version="0.3.0", summary="Client example",
                      license="MIT", support="https://example.org/issues",
                      manifest={"kind": "client.recipe@1", "urlField": "url", "credentialField": "token"})
    path = "studio/plugin.yml"
    github.manifests[path] = json.dumps(descriptor).encode()
    commit = "c" * 40
    github.trees[commit] = github.manifests.copy()
    with TestClient(create_app(), headers=LOOPBACK) as client:
        row, = client.post(API + "/github/discover", json={"url": PUBLISHER}).raise_for_status().json()
        row.pop("name")
        github.folder_index = [{**row, "status": "listed", "reviewed_by": "Community maintainers"}]
        body = {k: row[k] for k in ("id", "version", "digest")} | {"url": PUBLISHER, "registry": COMMUNITY}
        github.manifests[path] = json.dumps({**descriptor, "version": "0.3.1"}).encode()
        github.source_commits = {row["digest"]: commit}
        result = client.post(API + "/stage", json=body)
        assert result.status_code == 204, result.text
        staged = state(client)
        assert staged["staged"] == row["digest"] and staged["selected"] is None
        assert staged["releases"][row["digest"]]["version"] == "0.3.0"

        github.published_index = {"schema_version": 3, "registry_commit": github.commit,
                                  "entries": [{**github.folder_index[0], "commit": commit}]}
        github.source_commits = {}
        client.post(API + "/stage", json=body).raise_for_status()
        github.published_index["registry_commit"] = "d" * 40
        assert client.post(API + "/stage", json=body).status_code == 503
        github.published_index = None

        github.source_commits = {row["digest"]: "HEAD"}
        assert client.post(API + "/stage", json=body).status_code == 422
        github.source_commits = {}
        assert client.post(API + "/stage", json=body).status_code == 422
        github.source_commits = {row["digest"]: commit}
        github.trees[commit][path] = json.dumps({**descriptor, "manifest": {
            **descriptor["manifest"], "urlField": "changed"}}).encode()
        assert client.post(API + "/stage", json=body).status_code == 409


@pytest.mark.parametrize(("worker", "continuation", "expected"), [
    ("worker.py", False, "ade594b720d5ccf8aaea73672e25cc0d2d9cd6841bff22767eea00f1736731bc"),
    ("worker.py", True, "8dc8bdc0948b8cb1aede296a97d7d54d8adf9ef2cae7e19bf066eaef29905df1"),
    ("worker.mts", False, "05bc9fa49947e64c92a4b2da1cbf404c65a7d48c16c3874bf0fd7b66e85146da"),
    ("worker.mts", True, "fe91e8bf1c774c5d353ff322d51c354d5229e7100c42ace657d63efbbbc941b0"),
])
def test_publisher_reproduces_reviewed_worker_bytes(worker, continuation, expected):
    from sdk.mcpe_recipe.publisher import pack_source

    controller = {"point": "exposure.controller@1"}
    if continuation:
        controller["continuationVersion"] = 1
    descriptor = {"namespace": "test.example", "name": "ingress", "version": "1.0.0",
                  "worker": worker, "manifest": {"contributes": [controller]}}
    assert hashlib.sha256(pack_source(descriptor, b"// fixture\n")).hexdigest() == expected
