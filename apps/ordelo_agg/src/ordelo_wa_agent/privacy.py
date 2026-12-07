"""Deterministic screens around the peer's model: what may go in, and what may come out.

Ingress (``screen_question``): only short shopping-language questions with no digits, links, emails, order
references or credential markers reach the model or the conversation history. Anything else takes the fixed card.
Free-text name/address detection is unreliable, so the gate is narrow on purpose: it requires shopping vocabulary.

Egress (``screen_answer``): the model's text is the card body only. It must be short and plain, contain no link,
number or price (no discovery facts are validated yet, so the model may not state any), and must not ask for
personal details. Anything else is discarded and the fixed card is sent instead.
"""

import re

MAX_QUESTION = 300
MAX_ANSWER = 350

SHOPPING_LANGUAGE = re.compile(
    r"\b(collect\w*|deliver\w*|takeaway|take away|pick ?up|postcode|post code|menu|restaurants?|food|order\w*|"
    r"open|opening|hours|close[sd]?|town|area|near|local|nearby|cuisine|pizza|curry|burger\w*|chicken|kebab|"
    r"chinese|indian|thai|italian|vegan|vegetarian|halal|gluten|allerg\w*|spicy|dessert\w*|drinks?|breakfast|lunch|"
    r"dinner|tonight|today|tomorrow|cheap\w*|price\w*|cost\w*|fees?|minimum|pay|payment|cash|card|discount\w*|"
    r"offers?|deals?|ordelo|eat|hungry|dish\w*|meal\w*|available)\b",
    re.IGNORECASE,
)
_BLOCKED_IN = re.compile(
    r"\d|https?://|www\.|@|\bORDELO-|\b[A-Z0-9]{4}-[A-Z]{4}\b|\b(password|passcode|pin)\b",
    re.IGNORECASE,
)
_BLOCKED_OUT = re.compile(
    r"\d|£|\$|€|https?://|www\.|\.(com|co\.uk|app|uk)\b|@|"
    r"\b(your|the)\s+(phone|mobile|number|address|email|card|password|name|date of birth)\b|"
    r"\b(send|share|give|tell)\s+(me|us)\b",
    re.IGNORECASE,
)


def screen_question(text: str | None) -> str | None:
    """The question as it may be stored and sent to the model, or None for the fixed route."""
    if not isinstance(text, str):
        return None
    cleaned = " ".join(text.split())
    if not cleaned or len(cleaned) > MAX_QUESTION or _BLOCKED_IN.search(cleaned):
        return None
    if not SHOPPING_LANGUAGE.search(cleaned):
        return None
    return cleaned


def screen_answer(text: object) -> str | None:
    if not isinstance(text, str):
        return None
    cleaned = " ".join(text.split())
    if not cleaned or len(cleaned) > MAX_ANSWER or _BLOCKED_OUT.search(cleaned):
        return None
    return cleaned
