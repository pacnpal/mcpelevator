import re


def preview(inputs, services):
    title = inputs["title"].strip()
    if not title or len(title) > 200:
        return {"invalidField": "title"}
    pages = {}
    for page in inputs["pages"]:
        if not page["published"]:
            continue
        slug = page["slug"]
        uri = f"runbook://guides/{slug}"
        if (
            not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug)
            or uri in pages
            or not page["body"]
        ):
            return {"invalidField": "pages"}
        pages[uri] = page["body"]
    if not pages:
        return {"invalidField": "pages"}
    handoff = (
        f"Prepare the {title} handoff using these published guides:\n"
        + "\n".join(pages)
    )
    return {
        "title": title,
        "tools": ["search_runbooks"],
        "resources": list(pages),
        "prompts": ["handoff"],
        "publication": {"pages": pages, "messages": {"handoff": handoff}},
    }
