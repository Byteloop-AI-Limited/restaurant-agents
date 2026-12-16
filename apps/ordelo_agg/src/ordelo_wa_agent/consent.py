"""Ordelo marketing consent: the Yes/No card and its strict button callback (ADR-0028).

SQL: OrdeloAgent ordelo_datamodels/notifications/ordelo_wa_consent.sql
  ConsentIssuer.issue()    -> ordelo_wa_consent_issue, then ordelo_wa_consent_sent (via ThreadDatabase)
  Graph callback -> ordelo_wa_consent_choose on the claimed active thread.

The card carries two PyWa reply ``Button``s whose callback data is a strict peer payload: exact action and version,
``yes``/``no`` and an opaque one-use token. The database holds only the tokens' hashes, bound to the sender, the
original thread and the prompt generation, so editing a Yes payload into No, replaying an old card or tapping after
STOP or new activity changes nothing. The webhook is unsigned: the sender, inbox and context are claims checked
against the stored prompt, never authority on their own. The acknowledgement is sent only after the commit.

"""

import hashlib
import secrets
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

ACTION = "/OrdeloSelectConsent"
VERSION = 1
QUESTION = "Would you like to receive marketing messages from Ordelo?"
YES_ACK = "Thanks. We'll send you Ordelo offers and news. If you ever don't want them, just tell us."
NO_ACK = "Understood. We won't send Ordelo marketing updates."
EXPIRED = "That choice has expired, so nothing was changed."
PROMPT_TTL_MINUTES = 60


class ConsentData(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    a: Literal["/OrdeloSelectConsent"]
    v: Literal[1]
    r: Literal["yes", "no"]
    t: str

    @classmethod
    def parse(cls, raw: Any) -> "ConsentData | None":
        if not isinstance(raw, str) or len(raw) > 256:
            return None
        try:
            data = cls.model_validate_json(raw)
        except ValidationError:
            return None
        if not (40 <= len(data.t) <= 64) or not all(c.isalnum() or c in "-_" for c in data.t):
            return None
        return data


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def card_buttons(yes_token: str, no_token: str) -> list:
    from pywa.types import Button

    payload = lambda r, t: ConsentData(a=ACTION, v=VERSION, r=r, t=t).model_dump_json()  # noqa: E731
    return [Button(title="Yes", callback_data=payload("yes", yes_token)),
            Button(title="No", callback_data=payload("no", no_token))]


class ConsentIssuer:
    """Send the Yes/No card for a chat's exact idle thread (the stale-thread consent tool)."""

    def __init__(self, wa_client: Any, store: Any) -> None:
        self._wa, self._store = wa_client, store

    async def issue(self, sender: str, thread_id: str) -> str:
        yes, no = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        out = await self._store.consent_issue(sender, thread_id, token_hash(yes), token_hash(no), PROMPT_TTL_MINUTES)
        if out.get("result") != "issued":
            return str(out.get("result"))
        # One attempt; an ambiguous provider outcome is never resent (the prompt then simply expires).
        sent = await self._wa.send_message(to=sender, text=QUESTION, buttons=card_buttons(yes, no))
        message_id = getattr(sent, "id", None) or (sent if isinstance(sent, str) else None)
        if message_id:
            await self._store.consent_sent(sender, out["generation"], str(message_id))
        return "issued"
