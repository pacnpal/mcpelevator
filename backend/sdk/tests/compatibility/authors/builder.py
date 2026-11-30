def preview(inputs, read):
    step = "org.words/upper" if read.has_step("org.words/upper") else "org.words/format"
    return {
        "title": inputs["title"],
        "tools": ["run_workflow"],
        "resources": [],
        "prompts": [],
        "publication": {
            "pages": {},
            "messages": {},
            "workflow": [{**node, "step": step} for node in inputs["nodes"]],
        },
    }
