"""Route inbound shopping and order-scoped progress on the bound WhatsApp client.

S6: a postcode in the text, or a location pin (via location.postcode_for), becomes an opaque 2-hour hint
(OrdeloAgent ordering/ordelo_wa_hint.sql, ordelo_wa_hint_create) so the storefront's postcode box opens
pre-filled. The postcode never goes in the URL and is never logged.
"""

import asyncio
import hashlib
import secrets
from collections import OrderedDict
from typing import Any, Callable

from loguru import logger

from ordelo_wa_agent import messages
from ordelo_wa_agent.intent import classify
from ordelo_wa_agent.location import POSTCODE, postcode_for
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
    def __init__(self, settings: Any, wa_client: Any, storefront: Any, progress: Progress,
                 locate: Callable[..., Any] = postcode_for) -> None:
        self._s = settings
        self._locate = locate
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
        pin = getattr(message, "location", None)
        if not text and pin is not None:
            await self._wa.send_message(to=sender, text=await self._location_reply(pin))
            return
        intent = classify(text, self._s.towns)
        reply = await self._progress.reply(intent.kind, sender, text)
        await self._wa.send_message(to=sender, text=reply or await self._reply_for(intent))

    async def _reply_for(self, intent) -> str:
        if intent.kind == "other":
            return messages.HELP
        try:
            if intent.postcode_hint and POSTCODE.match(intent.postcode_hint):
                hinted = await self._hinted_link(intent.postcode_hint)
                if hinted:
                    return messages.SHOPPING_LINK_HINT.format(url=hinted, postcode=intent.postcode_hint)
            return messages.SHOPPING_LINK.format(url=await self._storefront.link(intent.town_hint))
        except Exception as exc:  # absent/invalid config row or database error
            logger.warning("ordelo_wa: storefront link unavailable error_type={}", type(exc).__name__)
            return messages.ENTRY_UNAVAILABLE

    async def _location_reply(self, pin: Any) -> str:
        try:
            postcode = await self._locate(getattr(pin, "latitude", None), getattr(pin, "longitude", None))
            hinted = await self._hinted_link(postcode) if postcode else None
            if hinted:
                return messages.SHOPPING_LINK_HINT.format(url=hinted, postcode=postcode)
            return messages.LOCATION_UNKNOWN.format(url=await self._storefront.link(None))
        except Exception as exc:
            logger.warning("ordelo_wa: location reply failed error_type={}", type(exc).__name__)
            return messages.ENTRY_UNAVAILABLE

    async def _hinted_link(self, postcode: str) -> str | None:
        """<storefront>/town?via=wa&hint=<token>, or None when the hint can't be stored (the plain link follows)."""
        token = secrets.token_urlsafe(32)
        try:
            stored = await asyncio.to_thread(lambda: self._s.database_client.rpc(
                "ordelo_wa_hint_create",
                {"p_token_hash": hashlib.sha256(token.encode()).hexdigest(), "p_postcode": postcode},
            ).execute().data)
        except Exception as exc:
            logger.warning("ordelo_wa: postcode hint unavailable error_type={}", type(exc).__name__)
            return None
        if stored is not True:
            return None
        return f"{await self._storefront.link(None)}&hint={token}"
