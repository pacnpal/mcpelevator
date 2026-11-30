def preview(inputs, read):
    nodes = inputs["nodes"] or [
        {"id": "caption", "step": step, "source": "", "prefix": ""}
        for step in read.implementations("org.editors/headline@1", "caption")[:1]
    ]
    return {
        "title": inputs["title"],
        "tools": ["run_workflow"],
        "resources": [],
        "prompts": [],
        "publication": {"pages": {}, "messages": {}, "workflow": nodes},
    }
