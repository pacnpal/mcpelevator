"""Only explicit operator review reads the plugin mount during a recovery boot."""

import hashlib
import os
import stat
from functools import lru_cache

from app.config import get_settings

MAX_PACKAGE_BYTES = 131_072


def manifests(root=None, *, inventory=False):
    settings = get_settings()
    if settings.plugin_recovery and not inventory:
        return ()
    root = root if root is not None else settings.data_dir / "plugins"
    return sorted(root.glob("*/*.json"))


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


def mounted_digest(package):
    namespace, name = package.split("/")
    path = get_settings().data_dir / "plugins" / namespace / f"{name}.json"
    try:
        info = path.lstat()
        if path.parent.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_PACKAGE_BYTES:
            return None
        return _digest(path, _file_identity(info))
    except OSError:
        return None
