def preview(inputs, services):
    return {
        "title": inputs["title"].upper(),
        "tools": ["search"],
        "resources": [],
        "prompts": [],
    }
