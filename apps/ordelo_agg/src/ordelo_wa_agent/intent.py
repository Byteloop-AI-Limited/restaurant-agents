"""Deterministic intent classification for unsigned inbound text (no model, no lookup).

Order matters: STOP, saved-details checks and invitations are recognised before shopping, so none of them ever
provisions a shopper. Hints are optional and unconfirmed; only a town from the configured list ever reaches the link.
"""

import re
from dataclasses import dataclass
from typing import Literal

Kind = Literal["stop", "saved_details", "invitation", "shopping", "other"]

_STOP = re.compile(r"^\s*(stop|unsubscribe|stop updates|cancel updates)\s*[.!]?\s*$", re.IGNORECASE)
# S5 invitations carry an opaque token; S1 only recognises the shape so it is never treated as shopping.
_INVITATION = re.compile(r"\bORDELO-INV-[A-Za-z0-9_-]{16,}\b")
# S1a: the checkout page's "Use my saved details" prefill (OrdeloAgent ordering/ordelo_wa_profile.sql).
_SAVED_DETAILS = re.compile(r"\bORDELO-ME-[A-Za-z0-9_-]{16,}")
_SHOPPING_WORDS = re.compile(
    r"\b(order|ordering|menu|food|hungry|takeaway|take away|delivery|collect|collection|start|hi|hello|hey)\b",
    re.IGNORECASE,
)
_POSTCODE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*(\d[A-Z]{2})\b", re.IGNORECASE)


@dataclass(frozen=True)
class Intent:
    kind: Kind
    town_hint: str | None = None
    postcode_hint: str | None = None


def classify(text: str | None, towns: tuple[str, ...] = ()) -> Intent:
    text = (text or "")[:1000]
    if _STOP.match(text):
        return Intent("stop")
    if _SAVED_DETAILS.search(text):
        return Intent("saved_details")
    if _INVITATION.search(text):
        return Intent("invitation")
    postcode = _POSTCODE.search(text)
    postcode_hint = f"{postcode.group(1)} {postcode.group(2)}".upper() if postcode else None
    lowered = text.lower()
    town_hint = next((t for t in towns if re.search(rf"\b{re.escape(t.replace('-', ' '))}\b", lowered.replace("-", " "))), None)
    if _SHOPPING_WORDS.search(text) or postcode_hint or town_hint:
        return Intent("shopping", town_hint, postcode_hint)
    return Intent("other")
