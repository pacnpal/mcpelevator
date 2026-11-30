"""Resolve operator files and the SQLite-selected revisions of managed packages."""

import hashlib
import os
import stat
from functools import lru_cache
from pathlib import Path

from app.config import get_settings
from app.db import repo

PIN_PREFIX = "plugin.recipe:"
ACTIVE = "plugins.selected"
STATIC_LIMIT = 16_384
MAX_PACKAGE_BYTES = 131_072


def blob_path(root, identity, digest):
    store = (Path(root).parent / "plugin-revisions").resolve()
    path = store / digest / (identity + ".json")
    if not path.resolve().is_relative_to(store):
        raise ValueError("Invalid managed package path")
    return path


def selected_path(root, identity, digest):
    if digest is None:
        return root / (identity + ".json")
    # A mount added later cannot replace the selected, digest-verified release.
    return blob_path(root, identity, digest)


def read_bytes(path, limit):
    if (
        path is None
        or path.parent.is_symlink()
        or path.is_symlink()
        or not path.is_file()
    ):
        raise ValueError("Package is missing or unreadable")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Package exceeds its size limit")
    return data


def load_packages(parse, limit, *, root=None, inventory=False, session=None):
    settings = get_settings()
    if settings.plugin_recovery and not inventory:
        return []
    root = Path(root) if root is not None else settings.data_dir / "plugins"
    active = repo.setting_get(session, ACTIVE, {}) if session is not None else {}
    paths = {f"{p.parent.name}/{p.stem}": (p, None) for p in root.glob("*/*.json")}
    for identity, digest in active.items():
        paths[identity] = selected_path(root, identity, digest), digest
    found = []
    for identity, (path, expected) in sorted(paths.items()):
        try:
            data = read_bytes(path, limit)
            digest = hashlib.sha256(data).hexdigest()
            if expected and digest != expected:
                continue
            bundle = parse(data, digest)
            if bundle.pin_key == PIN_PREFIX + identity:
                found.append(bundle)
        except (OSError, ValueError, RecursionError):
            continue
    return found


@lru_cache(maxsize=128)
def _digest(path, file_identity):
    # Reuse the digest only for the same inode, change time, modification time and size.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if _file_identity(os.fstat(fd)) != file_identity:
            return None
        data = stream.read(MAX_PACKAGE_BYTES + 1)
    return hashlib.sha256(data).hexdigest() if len(data) <= MAX_PACKAGE_BYTES else None


def _file_identity(info):
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size


def mounted_digest(package, selected):
    path = selected_path(get_settings().data_dir / "plugins", package, selected.get(package))
    if path is None:
        return None
    try:
        info = path.lstat()
        if path.parent.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_PACKAGE_BYTES:
            return None
        return _digest(path, _file_identity(info))
    except OSError:
        return None
