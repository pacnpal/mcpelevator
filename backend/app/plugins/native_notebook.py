"""Snapshot a reviewed pair of Notebook Studio cells through its pinned worker."""

import hashlib
import json

from app.plugins.blueprints import WireModel
from app.plugins.changes import Identifier, Source, call
from app.plugins.worker import capacity
from pydantic import RootModel


class NativeCell(WireModel):
    id: Identifier
    revision: Identifier
    source: Source


async def native_snapshot(provider, directory, lab, selection):
    cells = [selection["first_cell"], selection["second_cell"]]
    binding = {
        "document": selection["notebook"],
        "execution_target": selection["execution_target"],
    }
    with capacity(provider.id):
        result = await call(
            provider,
            "readCells",
            {"workspace": str(directory), **binding, "cells": cells},
            RootModel[tuple[NativeCell, NativeCell]],
        )
    if [cell.id for cell in result.root] != cells:
        raise ValueError("Unexpected notebook cells")
    sources = [cell.model_dump() for cell in result.root]
    snapshot = json.dumps([binding, sources], sort_keys=True).encode()
    cited = [{**cell, "target": {**binding, "cell": cell["id"]}} for cell in sources]
    return {
        "lab": lab,
        "notebook": binding["document"],
        "revision": hashlib.sha256(snapshot).hexdigest(),
        "cells": cells,
    }, cited
