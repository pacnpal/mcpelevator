def invoke(step, inputs):
    return inputs["prefix"] + inputs["value"].strip()
