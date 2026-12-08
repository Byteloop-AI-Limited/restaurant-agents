"""Overwatch-only chat commands, mirroring SFCS: exact "/reset" and "/debug" (case-insensitive, whole message).

They are handled before thread allocation and never reach the graph or the transcript. A non-overwatch "/reset"
gets the SFCS refusal; a non-overwatch "/debug" is dropped silently. The overwatch check fails closed.
"""

from typing import Any

RESET, DEBUG = "/reset", "/debug"
RESET_DONE = "Starting new conversation"
RESET_REFUSED = "Reset is not available. Please continue in this conversation."
DEBUG_TITLE = "*Debug State*"
NO_THREAD = f"{DEBUG_TITLE}\nNo active thread"
WA_TEXT_LIMIT = 4096
VALUE_LIMIT = 300
PREVIEW = 80


def command(text: Any) -> str | None:
    """The command when the whole message is one, else None ("please /reset" is ordinary text)."""
    value = text.strip().lower() if isinstance(text, str) else ""
    return value if value in (RESET, DEBUG) else None


def _clip(value: Any, limit: int = VALUE_LIMIT) -> str:
    text = str(value).replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + "…"


def _orders(linked: Any) -> str:
    if not isinstance(linked, dict) or not linked:
        return "{}"
    parts = []
    for number, order in linked.items():
        order = order if isinstance(order, dict) else {}
        collection = (order.get("flags") or {}).get("collection")
        mode = "collection" if collection is True else "delivery" if collection is False else "?"
        state = (order.get("milestone") or {}).get("state", "?")
        parts.append(f"{number} {state} {mode} v{order.get('version', '?')}")
    return "; ".join(parts)


def debug_text(thread_id: str | None, state: dict | None) -> str:
    if not thread_id:
        return NO_THREAD
    lines = [DEBUG_TITLE, f"thread_id: {thread_id}"]
    state = dict(state or {})
    messages = state.pop("messages", None) or []
    lines.append(f"messages: {len(messages)}")
    for msg in messages[-3:]:
        content = getattr(msg, "content", "")
        content = content if isinstance(content, str) else str(content)
        lines.append(f"  {type(msg).__name__}: {_clip(content, PREVIEW)}")
    for key in sorted(state):
        value = _orders(state[key]) if key == "linked_orders" else state[key]
        lines.append(f"{key}: {_clip(value)}")
    text = "\n".join(lines)
    return text if len(text) <= WA_TEXT_LIMIT else text[: WA_TEXT_LIMIT - 1] + "…"
