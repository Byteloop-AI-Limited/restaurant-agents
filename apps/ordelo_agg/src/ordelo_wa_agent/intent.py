"""Deterministic intent classification for unsigned inbound text (no model, no lookup).

Order matters: STOP, saved-details checks and invitations are recognised before shopping, so none of them ever
provisions a shopper. Hints are optional and unconfirmed; only a town from the configured list ever reaches the link.

S1 conversation: ``status`` is an explicit order-status predicate (an order reference, "where is my order?", "is it
ready?", "track my order"); generic shopping questions such as "where can I order?" are not status. ``followup`` is a
genuine question with no postcode in it: it may go to the peer's model (inbound.py), always with a fixed fallback.
A typed postcode, a menu/link request or a named town keeps the fixed card route. A clipped or malformed credential
marker (ORDELO-INV-/ORDELO-ME- prefix) is ``other`` so it never reaches shopping or the model.
"""

import re
from dataclasses import dataclass

from ordelo_wa_agent.privacy import SHOPPING_LANGUAGE
from typing import Literal

Kind = Literal["stop", "stop_updates", "saved_details", "invitation", "status", "shopping", "followup", "other"]

# Bare STOP ends Ordelo marketing AND current order updates (dual STOP, ADR-0028); the aliases stay order-updates-only.
_STOP = re.compile(r"^\s*stop\s*[.!]?\s*$", re.IGNORECASE)
_STOP_UPDATES = re.compile(r"^\s*(unsubscribe|stop updates|cancel updates)\s*[.!]?\s*$", re.IGNORECASE)
# S5 invitations carry an opaque token; S1 only recognises the shape so it is never treated as shopping.
_INVITATION = re.compile(r"\bORDELO-INV-[A-Za-z0-9_-]{16,}\b")
# S1a: the checkout page's "Use my saved details" prefill (OrdeloAgent ordering/ordelo_wa_profile.sql).
_SAVED_DETAILS = re.compile(r"\bORDELO-ME-[A-Za-z0-9_-]{16,}")
_SHOPPING_WORDS = re.compile(
    r"\b(order|ordering|menu|food|hungry|takeaway|take away|delivery|collect|collection|start|hi|hello|hey)\b",
    re.IGNORECASE,
)
_MARKER = re.compile(r"ORDELO-(INV|ME)\b", re.IGNORECASE)
_REFERENCE = re.compile(r"\b[A-Z0-9]{4}-[A-Z]{4}-\d+\b", re.IGNORECASE)
_STATUS = re.compile(
    r"^\s*(status|order status|track(ing)?( my order)?|is it ready|eta|refund)\s*[.!?]*\s*$"
    r"|\b(where('?s| is| are)|when('?s| is| will)|is|has|track|status of|what('?s| is| did))\b[^?.!]{0,40}?"
    r"\b(my|our)\s+(order|food|delivery|rider|meal|takeaway|code|receipt)\b"
    r"|\bwhat did i order\b",
    re.IGNORECASE,
)
_QUESTION = re.compile(
    r"\?|^\s*(can|could|do|does|is|are|what|which|where|when|how|why|who|will|would|should|any|anything)\b",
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
    if _STOP_UPDATES.match(text):
        return Intent("stop_updates")
    if _SAVED_DETAILS.search(text):
        return Intent("saved_details")
    if _INVITATION.search(text):
        return Intent("invitation")
    if _MARKER.search(text):
        return Intent("other")
    if _REFERENCE.search(text) or _STATUS.search(text):
        return Intent("status")
    postcode = _POSTCODE.search(text)
    postcode_hint = f"{postcode.group(1)} {postcode.group(2)}".upper() if postcode else None
    lowered = text.lower()
    town_hint = next((t for t in towns if re.search(rf"\b{re.escape(t.replace('-', ' '))}\b", lowered.replace("-", " "))), None)
    if postcode_hint:
        return Intent("shopping", town_hint, postcode_hint)
    if _QUESTION.search(text) and (SHOPPING_LANGUAGE.search(text) or town_hint):
        return Intent("followup", town_hint)
    if _SHOPPING_WORDS.search(text) or town_hint:
        return Intent("shopping", town_hint, postcode_hint)
    return Intent("other")
