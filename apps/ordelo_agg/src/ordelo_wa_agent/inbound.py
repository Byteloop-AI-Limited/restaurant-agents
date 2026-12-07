"""Inbound WhatsApp messages for the Ordelo number (unsigned: sender, text and id are claims).

Deterministic routing:
  STOP -> fixed acknowledgement (S1 has no subscriptions; S5 adds scoped STOP)
  invitation -> not available yet (S5)
  shopping -> the plain town link (storefront.py); no backend call, nothing stored about the sender
  other / non-text -> help text
No graph, model, thread or restaurant handler is involved. Repeated provider deliveries of the same
message id are dropped in-process.
"""

from collections import OrderedDict
from typing import Any

from loguru import logger

from ordelo_wa_agent import messages
from ordelo_wa_agent.intent import classify


class _Seen:
    """Bounded in-process memory of provider message ids (one worker per app)."""

    def __init__(self, limit: int = 5000) -> None:
        self._items: OrderedDict[str, None] = OrderedDict()
        self._limit = limit

    def add(self, key: str) -> bool:
        if key in self._items:
            return False
        self._items[key] = None
        if len(self._items) > self._limit:
            self._items.popitem(last=False)
        return True


class InboundHandler:
    def __init__(self, settings: Any, wa_client: Any, storefront: Any) -> None:
        self._s = settings
        self._wa = wa_client
        self._storefront = storefront
        self._seen = _Seen()

    async def __call__(self, client: Any, message: Any) -> None:
        # Only the client bound to this app may answer; a message from another client is ignored.
        if client is not self._wa:
            logger.error("ordelo_wa: message arrived on a foreign client; ignored")
            return
        message_id = str(getattr(message, "id", "") or "")
        if not message_id or not self._seen.add(message_id):
            return
        sender = str(getattr(getattr(message, "from_user", None), "wa_id", "") or "")
        text = getattr(message, "text", None)
        intent = classify(text if isinstance(text, str) else None, self._s.towns)
        await self._wa.send_message(to=sender, text=await self._reply_for(intent))

    async def _reply_for(self, intent) -> str:
        if intent.kind == "stop":
            return messages.STOPPED
        if intent.kind == "invitation":
            return messages.INVITATION_NOT_READY
        if intent.kind == "other":
            return messages.HELP
        try:
            return messages.SHOPPING_LINK.format(url=await self._storefront.link(intent.town_hint))
        except Exception as exc:  # absent/invalid config row or database error
            logger.warning("ordelo_wa: storefront link unavailable error_type={}", type(exc).__name__)
            return messages.ENTRY_UNAVAILABLE
