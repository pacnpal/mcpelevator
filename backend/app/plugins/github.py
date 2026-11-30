"""Resolve public GitHub coordinates to an immutable tag and verified asset bytes."""

import hashlib
import json
import re
from time import monotonic
from urllib.parse import quote

import httpx
import yaml
from sdk.mcpe_recipe.publisher import descriptor, manifest_path
from app.plugins.distribution import ASSET, Index, Release, inspect_package
from app.plugins.mount import MAX_PACKAGE_BYTES
from fastapi import HTTPException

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


class GitHub:
    def __init__(self, client):
        self.client = client

    def read(
        self,
        path,
        *,
        limit=INDEX_LIMIT,
        accept="application/vnd.github+json",
        asset=False,
        etag=None,
    ):
        headers = {"Accept": accept, "Accept-Encoding": "identity"}
        if etag:
            headers["If-None-Match"] = etag
        url = "https://api.github.com" + path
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

    def manifests(self, repository, ref="HEAD"):
        """Discover metadata from one Git tree. Read blobs by SHA at that snapshot."""
        tree = self.json(f"/repos/{repository}/git/trees/{ref}?recursive=1")
        if tree["truncated"]:
            raise ValueError("GitHub returned an incomplete repository tree")
        files = [
            item
            for item in tree["tree"]
            if item["type"] == "blob"
            and item["mode"] in {"100644", "100755"}
            and manifest_path(item["path"])
        ]
        if len(files) > 64 or sum(item["size"] for item in files) > INDEX_LIMIT:
            raise ValueError("Repository exceeds the YAML discovery limit")
        found = {}
        for item in files:
            sha = item["sha"]
            if item["size"] > 131072 or not re.fullmatch(r"[0-9a-f]{40}", sha):
                raise ValueError("Invalid or oversized YAML blob")
            data, _ = self.read(
                f"/repos/{repository}/git/blobs/{sha}",
                accept="application/vnd.github.raw+json",
                limit=131072,
            )
            try:
                doc = descriptor(data)
            except (yaml.YAMLError, RecursionError, ValueError) as exc:
                raise ValueError(f"Invalid YAML at {item['path']}") from exc
            if doc is None:
                continue
            name = doc["name"]
            if name in found:
                raise ValueError(f"Duplicate plugin name {name}")
            found[name] = {
                k: doc[k]
                for k in (
                    "namespace",
                    "name",
                    "version",
                    "summary",
                    "license",
                    "support",
                )
            }
            found[name]["path"] = item["path"]
        return found

    def discover(self, url):
        name, tag = coordinates(url)
        if tag:
            return self.release_options(url)
        self.repository(name)
        manifests = self.manifests(name)
        published = {}
        for option in self.release_options(name) if manifests else []:
            package, _, version = option["tag"].rpartition("-v")
            if package in manifests:
                published.setdefault(package, {})[version] = option["digest"]
        result = []
        for package, doc in sorted(manifests.items()):
            versions = published.get(package, {})
            versions.setdefault(doc["version"], None)
            for version in sorted(
                versions, key=lambda v: tuple(map(int, v.split("."))), reverse=True
            ):
                result.append(
                    {
                        **doc,
                        "id": f"{doc['namespace']}/{package}",
                        "version": version,
                        "tag": f"{package}-v{version}",
                        "digest": versions[version],
                    }
                )
        return result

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
        _, info = inspect_package(data)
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
        branch = quote(repo["default_branch"], safe="")
        raw, etag = self.read(
            f"/repos/{name}/branches/{branch}", etag=(previous or {}).get("etag")
        )
        if raw is None:
            return previous.copy()
        commit = json.loads(raw)["commit"]["sha"]
        if not re.fullmatch("[0-9a-f]{40}", commit):
            raise ValueError("Invalid registry snapshot commit")
        if previous and previous["commit"] == commit:
            return {**previous, "etag": etag}
        raw, _ = self.read(
            f"/repos/{name}/contents/v1/index.json?ref={commit}",
            accept="application/vnd.github.raw+json",
        )
        index = Index.model_validate_json(raw)
        return {
            "repository": name,
            "owner_id": ids[0],
            "repository_id": ids[1],
            "commit": commit,
            "etag": etag,
            "entries": [e.model_dump() for e in index.entries],
        }
