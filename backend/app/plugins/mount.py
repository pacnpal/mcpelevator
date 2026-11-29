"""Only explicit operator review reads the plugin mount during a recovery boot."""

from app.config import get_settings


def manifests(root=None, *, inventory=False):
    settings = get_settings()
    if settings.plugin_recovery and not inventory:
        return ()
    root = root if root is not None else settings.data_dir / "plugins"
    return sorted(root.glob("*/*.json"))
