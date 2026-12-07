"""Route inbound shopping and order-scoped progress on the bound WhatsApp client."""

from collections import OrderedDict
from typing import Any

from loguru import logger

from ordelo_wa_agent import messages
from ordelo_wa_agent.intent import classify
from ordelo_wa_agent.progress import PHONE, Progress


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
    def __init__(self, settings: Any, wa_client: Any, storefront: Any, progress: Progress) -> None:
        self._s = settings
        self._wa = wa_client
        self._storefront = storefront
        self._progress = progress
        self._seen = _Seen()

    async def __call__(self, client: Any, message: Any) -> None:
        # Only the client bound to this app may answer; a message from another client is ignored.
        if client is not self._wa:
            logger.error("ordelo_wa: message arrived on a foreign client; ignored")
            return
        inbox = getattr(getattr(message, "metadata", None), "phone_number_id", None)
        if inbox is not None and str(inbox) != self._s.inbox:
            return
        message_id = str(getattr(message, "id", "") or "")
        if not message_id or not self._seen.add(message_id):
            return
        sender = str(getattr(getattr(message, "from_user", None), "wa_id", "") or "")
        if not PHONE.fullmatch(sender):
            return
        raw = getattr(message, "text", None)
        text = raw[:1000] if isinstance(raw, str) else ""
        intent = classify(text, self._s.towns)
        reply = await self._progress.reply(intent.kind, sender, text)
        await self._wa.send_message(to=sender, text=reply or await self._reply_for(intent))

    async def _reply_for(self, intent) -> str:
        if intent.kind == "other":
            return messages.HELP
        try:
            return messages.SHOPPING_LINK.format(url=await self._storefront.link(intent.town_hint))
        except Exception as exc:  # absent/invalid config row or database error
            logger.warning("ordelo_wa: storefront link unavailable error_type={}", type(exc).__name__)
            return messages.ENTRY_UNAVAILABLE
