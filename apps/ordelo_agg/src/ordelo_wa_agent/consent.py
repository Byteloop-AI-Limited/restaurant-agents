"""Ordelo marketing consent: the Yes/No card and its strict button callback (ADR-0028).

SQL: OrdeloAgent ordelo_datamodels/notifications/ordelo_wa_consent.sql
  ConsentIssuer.issue()    -> ordelo_wa_consent_issue, then ordelo_wa_consent_sent (via ConversationStore)
  ConsentCallback.__call__ -> ordelo_wa_consent_choose + the deterministic close event (ConversationStore.consent)

The card carries two PyWa reply ``Button``s whose callback data is a strict peer payload: exact action and version,
``yes``/``no`` and an opaque one-use token. The database holds only the tokens' hashes, bound to the sender, the
original thread and the prompt generation, so editing a Yes payload into No, replaying an old card or tapping after
STOP or new activity changes nothing. The webhook is unsigned: the sender, inbox and context are claims checked
against the stored prompt, never authority on their own. The acknowledgement is sent only after the commit.
This module imports no restaurant callback class, sender or handler.
"""

import hashlib
import secrets
from typing import Any, Literal

from loguru import logger
from pydantic import BaseModel, ConfigDict, ValidationError

ACTION = "/OrdeloSelectConsent"
VERSION = 1
QUESTION = "Would you like to receive marketing messages from Ordelo?"
YES_ACK = "Thanks. We'll send you Ordelo offers and news. Reply STOP at any time to stop them."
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


def is_consent_callback(_: Any, callback: Any) -> bool:
    """PyWa filter: only this peer's consent action reaches the handler (restaurant /SelectConsent never does)."""
    data = getattr(callback, "data", None)
    return isinstance(data, str) and f'"a":"{ACTION}"' in data


class ConsentIssuer:
    """Send the Yes/No card for a chat's exact idle thread (used by the idle close)."""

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


class ConsentCallback:
    """CallbackButtonHandler callback bound to the peer's own client, inbox and conversation store."""

    def __init__(self, settings: Any, wa_client: Any, store: Any) -> None:
        self._s, self._wa, self._store = settings, wa_client, store

    async def __call__(self, client: Any, callback: Any) -> None:
        from ordelo_wa_agent.progress import PHONE

        if client is not self._wa or self._store is None:
            return
        inbox = getattr(getattr(callback, "metadata", None), "phone_number_id", None)
        if inbox is not None and str(inbox) != self._s.inbox:
            return
        sender = str(getattr(getattr(callback, "from_user", None), "wa_id", "") or "")
        data = ConsentData.parse(getattr(callback, "data", None))
        if not PHONE.fullmatch(sender) or data is None:
            logger.info("ordelo_wa: consent callback rejected (shape)")
            return
        context = getattr(getattr(callback, "reply_to_message", None), "message_id", None)
        try:
            result = await self._store.consent(sender, token_hash(data.t), str(context) if context else None)
        except Exception as exc:  # nothing committed: no acknowledgement
            logger.warning("ordelo_wa: consent write failed error_type={}", type(exc).__name__)
            return
        logger.info("ordelo_wa: consent callback result={}", result)
        text = {"yes": YES_ACK, "no": NO_ACK}.get(result, EXPIRED)
        try:
            await self._wa.send_message(to=sender, text=text)
        except Exception as exc:  # the committed choice stands
            logger.warning("ordelo_wa: consent acknowledgement failed error_type={}", type(exc).__name__)
