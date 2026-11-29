"""A self-contained, synthetic shelf contributed by an external author."""

COLLECTIONS = {
    "coast": {
        "winds": ("Coastal observations", "Ada Chen", "Wind measurements at dawn."),
        "tides": ("Coastal observations", "Bea Silva", "Tidal measurements at dawn."),
    },
    "inland": {
        "winds": ("Inland observations", "Cora Shah", "Valley wind measurements at dawn."),
    },
}


def preview(inputs, services):
    collection = inputs["collection"]
    if collection not in COLLECTIONS:
        return {"invalidField": "collection"}
    pages = {}
    artifacts = {}
    for item, (title, author, passage) in COLLECTIONS[collection].items():
        uri = f"research://{collection}/{item}/passages/dawn"
        pages[uri] = passage
        artifacts[uri] = {
            "title": title,
            "citation": f'{author}, "{title}", dawn passage',
            "kind": "preview",
        }
    return {
        "title": f"Research Shelf: {collection}",
        "tools": ["find_papers"],
        "resources": list(pages),
        "prompts": [],
        "publication": {
            "pages": pages,
            "messages": {},
            "artifacts": artifacts,
            "workspace": {"id": collection, "label": f"{collection.title()} collection"},
        },
    }
