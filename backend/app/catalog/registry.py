"""The catalog source registry — the single source of truth for available directories.

Built-in sources retain their registry order and default. Approved contributions are
appended to the list served at ``GET /api/catalog/sources`` and rendered by the SPA.
"""

from __future__ import annotations

from sqlmodel import Session

from app.catalog.base import Source
from app.catalog.contributed import CatalogPackage, approved_sources
from app.catalog.glama import GlamaSource
from app.catalog.official import OfficialSource

# Order is the display order in the browse UI; the first is the default source.
_SOURCES: list[Source] = [
    OfficialSource(),
    GlamaSource(),
]

SOURCES: dict[str, Source] = {s.id: s for s in _SOURCES}
DEFAULT_SOURCE: str = _SOURCES[0].id


def enabled_sources() -> list[Source]:
    """Enabled built-ins in display order, also used by the catalog mirror."""
    return [s for s in _SOURCES if s.enabled()]


def get_source(source_id: str, session: Session) -> Source | CatalogPackage | None:
    """Resolve a currently enabled built-in or approved contributed source."""
    src = SOURCES.get(source_id)
    if src is not None:
        return src if src.enabled() else None
    return next((item for item in approved_sources(session) if item.id == source_id), None)


def source_list(session: Session) -> list[dict[str, str | None]]:
    """
    Return the catalog source descriptors used by the browse view.
    
    Returns:
        list[dict[str, str | None]]: A list of source descriptors containing each source's
        ``id``, ``label``, ``install_support`` and ``attribution_url`` values.
    """
    return [
        {
            "id": s.id,
            "label": s.label,
            "install_support": s.install_support,
            "attribution_url": s.attribution_url,
        }
        for s in [*enabled_sources(), *approved_sources(session)]
    ]
