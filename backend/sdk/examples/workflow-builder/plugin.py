def preview(inputs, read):
    return {
        "title": inputs["title"],
        "tools": ["run_workflow"],
        "resources": [],
        "prompts": [],
        "publication": {"pages": {}, "messages": {}, "workflow": inputs["nodes"]},
    }
