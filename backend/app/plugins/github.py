"""Resolve public GitHub coordinates to an immutable tag and verified asset bytes."""

import hashlib
import json
import re
from time import monotonic
from urllib.parse import quote

import httpx
import yaml
from sdk.mcpe_recipe.publisher import descriptor, manifest_path, pack_source, source_file
from app.plugins.distribution import (
    ASSET, PUBLISHED_INDEX_PATH, SOURCE_COMMITS_PATH, TRUSTED_REPOSITORIES_PATH, Commit, Index,
    PublishedIndex, Release, RepositoryIndex, RepositoryPackage,
    SourceCommits, inspect_package,
)
from app.plugins.mount import MAX_PACKAGE_BYTES
from fastapi import HTTPException
from pydantic import TypeAdapter, ValidationError

COMMUNITY = "mcpelevator/plugin-registry"
COMMUNITY_IDS = (363257414, 1478158232)
INDEX_LIMIT = 2 * 1024 * 1024
VERSION = r"v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
RELEASE_TAG = rf"(?:[a-z][a-z0-9-]{{0,79}}-)?{VERSION}"
COORDINATES = re.compile(
    rf"(?:https://github\.com/)?([A-Za-z0-9-]{{1,39}}/[A-Za-z0-9_.-]{{1,100}})(?:/releases/tag/({RELEASE_TAG}))?/?",
    re.ASCII,
)


def coordinates(value):
    match = COORDINATES.fullmatch(value.strip())
    if not match or match[1].split("/")[1] in (".", ".."):
        raise ValueError(
            "Enter a public GitHub owner/repo or an exact plugin release URL"
        )
    return match[1].lower(), match[2]


def package_info(data):
    try:
        _, info = inspect_package(data)
    except ValidationError:
        raise ValueError(
            "This gateway cannot validate the plugin manifest. Check the plugin’s required "
            "gateway version and the publisher’s manifest before retrying."
        ) from None
    return info


def packages_from_tree(repo, files, read_blob, *, identity=None):
    manifests = [p for p in sorted(files) if manifest_path(p)]
    if len(manifests) > 64 or sum(files[p]["size"] for p in manifests) > INDEX_LIMIT:
        raise ValueError("Repository exceeds the YAML discovery limit")
    remaining = INDEX_LIMIT * 4

    def blob(path, limit):
        nonlocal remaining
        file = files.get(path)
        if not file or not re.fullmatch(r"[0-9a-f]{40}", file["sha"]) or file["size"] > min(limit, remaining):
            raise ValueError(f"Expected a bounded ordinary file: {path}")
        data = read_blob(file["sha"], min(limit, remaining))
        remaining -= len(data)
        return data

    found = {}
    names = set()
    for path in manifests:
        try:
            doc = descriptor(blob(path, 131072))
        except (yaml.YAMLError, RecursionError, ValueError) as exc:
            raise ValueError(f"Invalid YAML at {path}") from exc
        if doc is None:
            continue
        name = doc["name"]
        if name in names:
            raise ValueError(f"Duplicate plugin name {name}")
        names.add(name)
        package_id = f"{doc['namespace']}/{name}"
        if identity is not None and identity != package_id:
            continue
        filename = source_file(doc)
        source = blob(path.split("/")[0] + "/" + filename, MAX_PACKAGE_BYTES) if filename else None
        data = pack_source(doc, source)
        info = package_info(data)
        if (info.id, info.version) != (package_id, doc["version"]):
            raise ValueError("Package identity differs from its YAML")
        package = RepositoryPackage(**info.model_dump(), repository=repo["full_name"],
            owner_id=repo["owner"]["id"], repository_id=repo["id"], path=path,
            size=len(data), digest=hashlib.sha256(data).hexdigest())
        found[package_id] = (package, data, {k: doc[k] for k in ("summary", "license", "support")})
    return found


class GitHub:
    def __init__(self, client):
        self.client = client

    def read(self, path, **options):
        return self.read_url("https://api.github.com" + path, **options)

    def read_url(
        self,
        url,
        *,
        limit=INDEX_LIMIT,
        accept="application/vnd.github+json",
        asset=False,
        etag=None,
        optional=False,
    ):
        headers = {"Accept": accept, "Accept-Encoding": "identity"}
        if etag:
            headers["If-None-Match"] = etag
        deadline = monotonic() + 25
        for _ in range(3):
            with self.client.stream(
                "GET", url, headers=headers, follow_redirects=False
            ) as res:
                if res.status_code == 304 and etag:
                    return None, etag
                if res.is_redirect and asset:
                    dest = httpx.URL(res.headers.get("location", ""))
                    if (
                        dest.scheme != "https"
                        or dest.host
                        not in {
                            "release-assets.githubusercontent.com",
                            "objects.githubusercontent.com",
                        }
                        or dest.port not in (None, 443)
                        or dest.userinfo
                    ):
                        raise ValueError("Unexpected release asset redirect")
                    url = str(dest)
                    continue
                if res.status_code == 404 and optional:
                    return None, None
                if res.status_code != 200:
                    raise HTTPException(
                        502,
                        f"GitHub returned HTTP {res.status_code}. Check the public repository, release or rate limit.",
                    )
                data = bytearray()
                for chunk in res.iter_bytes(16384):
                    if len(data) + len(chunk) > limit or monotonic() > deadline:
                        raise ValueError("GitHub response exceeded its limit")
                    data.extend(chunk)
                return bytes(data), res.headers.get("etag")
        raise ValueError("Too many GitHub redirects")

    def json(self, path):
        return json.loads(self.read(path)[0])

    def repository(self, name):
        name, tag = coordinates(name)
        if tag:
            raise ValueError("A registry or publisher repository is required")
        repo = self.json(f"/repos/{name}")
        if repo["private"] or repo["full_name"].lower() != name:
            raise ValueError("Repository moved or is not public")
        return repo

    def default_commit(self, repo):
        branch = quote(repo["default_branch"], safe="")
        return TypeAdapter(Commit).validate_python(
            self.json(f"/repos/{repo['full_name']}/branches/{branch}")["commit"]["sha"]
        )

    def published_index(self, name, *, optional=False):
        owner, project = name.split("/")
        host = f"{owner}.github.io"
        prefix = "" if project == host else f"/{project}"
        raw, _ = self.read_url(f"https://{host}{prefix}/{PUBLISHED_INDEX_PATH}", optional=optional)
        return raw

    def reviewed_commit(self, snapshot, digest):
        raw, _ = self.read(
            f"/repos/{snapshot['repository']}/contents/{SOURCE_COMMITS_PATH}?ref={snapshot['revision']}",
            accept="application/vnd.github.raw+json", optional=True,
        )
        if raw is None:
            return None  # Registries predating source pins can still serve matching bytes.
        commits = SourceCommits.model_validate_json(raw).root
        if digest not in commits:
            raise ValueError("The registry has no reviewed source commit for this package")
        return commits[digest]

    def folder_packages(self, repository, *, identity=None, commit=None):
        repo = self.repository(repository)
        ref = "HEAD" if commit is None else TypeAdapter(Commit).validate_python(commit)
        tree = self.json(f"/repos/{repository}/git/trees/{ref}?recursive=1")
        if tree["truncated"]:
            raise ValueError("GitHub returned an incomplete repository tree")
        files = {f["path"]: f for f in tree["tree"] if f["type"] == "blob" and f["mode"] in {"100644", "100755"}}
        def read_blob(sha, limit):
            data, _ = self.read(f"/repos/{repository}/git/blobs/{sha}", accept="application/vnd.github.raw+json", limit=limit)
            return data

        return packages_from_tree(repo, files, read_blob, identity=identity)

    def discover(self, url):
        repository, tag = coordinates(url)
        if tag:
            return self.release_options(url)
        return [{**package.model_dump(), **metadata, "name": package.id.split("/")[1]}
                for package, _, metadata in self.folder_packages(repository).values()]

    def releases(self, name, tag):
        if tag:
            yield self.json(f"/repos/{name}/releases/tags/{tag}")
            return
        for page in range(1, 42):
            batch = self.json(f"/repos/{name}/releases?per_page=25&page={page}")
            if page == 41 and batch:
                raise ValueError("Repository release history exceeds 1000 releases")
            yield from batch
            if len(batch) < 25:
                return

    def release_options(self, url):
        name, tag = coordinates(url)
        options = []
        for release in self.releases(name, tag):
            if (
                release["draft"]
                or release.get("immutable") is not True
                or not re.fullmatch(RELEASE_TAG, release["tag_name"], re.ASCII)
            ):
                continue
            asset = self.package_asset(release)
            if asset:
                options.append(
                    {
                        "tag": release["tag_name"],
                        "digest": asset["digest"].removeprefix("sha256:"),
                    }
                )
        return options

    @staticmethod
    def package_asset(release):
        assets = [
            a
            for a in release["assets"]
            if a["name"] == ASSET and a["state"] == "uploaded"
        ]
        if len(assets) == 1:
            asset = assets[0]
            if 0 < asset["size"] <= MAX_PACKAGE_BYTES and re.fullmatch(
                r"sha256:[0-9a-f]{64}", asset.get("digest") or ""
            ):
                return asset
        return None

    def release(self, repository, tag):
        if not re.fullmatch(RELEASE_TAG, tag, re.ASCII):
            raise ValueError("Select an exact plugin release tag")
        repo = self.repository(repository)
        path = "/repos/" + repo["full_name"]
        release = self.json(f"{path}/releases/tags/{tag}")
        if (
            release.get("immutable") is not True
            or release["draft"]
            or release["tag_name"] != tag
        ):
            raise ValueError("Select a published immutable release")
        asset = self.package_asset(release)
        if not asset:
            raise ValueError(
                "Expected one bounded plugin.mcpe.json asset with a SHA-256 digest"
            )
        obj = self.json(f"{path}/git/ref/tags/{tag}")["object"]
        for _ in range(5):
            if not re.fullmatch(r"[0-9a-f]{40}", obj["sha"]):
                raise ValueError("Invalid Git tag target")
            if obj["type"] == "commit":
                break
            if obj["type"] != "tag":
                raise ValueError("Release tag must resolve to a commit")
            obj = self.json(f"{path}/git/tags/{obj['sha']}")["object"]
        else:
            raise ValueError("Release tag nesting exceeded")
        data, _ = self.read(
            f"{path}/releases/assets/{int(asset['id'])}",
            limit=asset["size"],
            accept="application/octet-stream",
            asset=True,
        )
        digest = hashlib.sha256(data).hexdigest()
        if len(data) != asset["size"] or asset["digest"] != "sha256:" + digest:
            raise ValueError("Release asset length or SHA-256 mismatch")
        info = package_info(data)
        return Release(
            **info.model_dump(),
            repository=repo["full_name"],
            owner_id=repo["owner"]["id"],
            repository_id=repo["id"],
            tag=tag,
            commit=obj["sha"],
            release_id=release["id"],
            asset_name=ASSET,
            asset_id=asset["id"],
            size=len(data),
            digest=digest,
        ), data

    def snapshot(self, name, previous):
        repo = self.repository(name)
        ids = repo["owner"]["id"], repo["id"]
        if (
            previous
            and ids != (previous["owner_id"], previous["repository_id"])
            or name == COMMUNITY
            and ids != COMMUNITY_IDS
        ):
            raise ValueError(
                "Registry ownership changed. Review the source before adding it again."
            )
        revision = self.default_commit(repo)
        trust, _ = self.read(
            f"/repos/{name}/contents/{TRUSTED_REPOSITORIES_PATH}?ref={revision}",
            accept="application/vnd.github.raw+json", optional=True,
        )
        if trust is not None:
            raw = self.published_index(name)
            index = PublishedIndex.model_validate_json(raw)
            if index.registry_commit != revision:
                raise HTTPException(503, "The registry is publishing its updated trusted catalog. Try again shortly.")
            return {
                "repository": name, "owner_id": ids[0], "repository_id": ids[1],
                "revision": hashlib.sha256(raw).hexdigest(), "schema_version": index.schema_version,
                "entries": [entry.model_dump() for entry in index.entries],
            }
        cached = previous if previous and previous.get("revision") == revision else {}
        raw, etag = self.read(
            f"/repos/{name}/contents/v2/index.json?ref={revision}",
            accept="application/vnd.github.raw+json", optional=True,
            etag=cached.get("etag") if cached.get("schema_version") == 2 else None,
        )
        if raw is None and etag:
            return previous.copy()
        if raw is not None:
            index = RepositoryIndex.model_validate_json(raw)
        else:
            raw, _ = self.read(f"/repos/{name}/contents/v1/index.json?ref={revision}",
                               accept="application/vnd.github.raw+json")
            index = Index.model_validate_json(raw)
        return {
            "repository": name,
            "owner_id": ids[0],
            "repository_id": ids[1],
            "revision": revision,
            "schema_version": index.schema_version,
            "etag": etag,
            "entries": [e.model_dump() for e in index.entries],
        }
