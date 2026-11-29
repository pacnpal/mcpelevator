def preview(inputs, services):
    if not 1 <= len(inputs["steps"]) <= 8:
        return {"invalidField": "steps"}
    nodes = [
        {
            "id": f"step-{i + 1}",
            "source": f"step-{i}" if i else "",
            "prefix": "",
            "step": selected["step"],
        }
        for i, selected in enumerate(inputs["steps"])
    ]
    return {
        "title": inputs["title"],
        "tools": ["prepare_replacement"],
        "resources": [],
        "prompts": [],
        "publication": {"pages": {}, "messages": {}, "workflow": nodes},
    }
