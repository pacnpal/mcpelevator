from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from headline import Headline, HeadlineResult


def invoke(step: str, data: "Headline", config: dict | None = None) -> "HeadlineResult":
    text = data["headline"].strip()
    caption = text.upper() if step.endswith("/upper") else text[:1].upper() + text[1:]
    edition = (config or {}).get("edition")
    return f"{edition}: {caption}" if edition else caption
