"""Route inbound shopping and order-scoped progress on the bound WhatsApp client.

S6: a postcode in the text, or a location pin (via location.postcode_for), becomes an opaque 2-hour hint
(OrdeloAgent ordering/ordelo_wa_hint.sql, ordelo_wa_hint_create) so the storefront's postcode box opens
pre-filled. The postcode never goes in the URL and is never logged.
Chat-started updates: every shopping link also carries an opaque entry token for this chat
(ordering/ordelo_wa_entry.sql, ordelo_wa_entry_create); the first ?via=wa checkout it leads to claims it and
the order is subscribed to this chat by default. Without a stored entry the plain link is sent.
S1 conversation: every shopping reply is one Ordelo menu card (menu_card.py) whose "Open menu" button carries that
link. The card is sent without waiting for, or depending on, the conversation store: in parallel the chat's durable
thread is started or resumed and the menu event recorded (conversation.py). A store failure never changes the reply.
"""

import asyncio
import hashlib
import secrets
from collections import OrderedDict
from typing import Any, Callable

from loguru import logger

from ordelo_wa_agent import messages
from ordelo_wa_agent.menu_card import send_menu_card
from ordelo_wa_agent.privacy import screen_question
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


RECORD_TIMEOUT = 8.0
FOLLOWUP_TIMEOUT = 20.0


class InboundHandler:
    def __init__(self, settings: Any, wa_client: Any, storefront: Any, progress: Progress,
                 locate: Callable[..., Any] = postcode_for, conversation: Any = None,
                 responder: Any = None) -> None:
        self._s = settings
        self._conversation = conversation
        self._responder = responder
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
            await self._shopping_turn(sender, self._location_card(pin, sender))
            return
        intent = classify(text, self._s.towns)
        reply = await self._progress.reply(intent.kind, sender, text)
        if reply:
            await self._wa.send_message(to=sender, text=reply)
        elif intent.kind == "other":
            await self._wa.send_message(to=sender, text=messages.HELP)
        elif intent.kind == "followup":
            await self._followup_turn(sender, text, intent)
        else:
            await self._shopping_turn(sender, self._shopping_card(intent, sender))

    async def _shopping_turn(self, sender: str, card: Any) -> None:
        """Send the card and, independently, record the turn on the chat's thread; await both."""
        sent, _ = await asyncio.gather(self._send_card(sender, card), self._record(sender), return_exceptions=True)
        if isinstance(sent, BaseException):  # surfaced only after the record finished: no task outlives the handler
            raise sent

    async def _followup_turn(self, sender: str, text: str, intent) -> None:
        """A genuine question: the model's screened answer on the usual card, else exactly the fixed card."""
        question = screen_question(text)
        if question is None or self._conversation is None or self._responder is None:
            await self._shopping_turn(sender, self._shopping_card(intent, sender))
            return
        try:
            answer = await asyncio.wait_for(
                self._conversation.followup(sender, question, lambda turns: self._responder(sender, turns, question)),
                FOLLOWUP_TIMEOUT,
            )
        except Exception as exc:
            logger.warning("ordelo_wa: follow-up failed error_type={}", type(exc).__name__)
            answer = None
        if answer is None:
            await self._shopping_turn(sender, self._shopping_card(intent, sender))
            return
        built = await self._shopping_card(intent, sender)
        if built is None:
            await self._wa.send_message(to=sender, text=messages.ENTRY_UNAVAILABLE)
            return
        body, url = built
        note = messages.UPDATES_NOTE if body.endswith(messages.UPDATES_NOTE) else ""
        await send_menu_card(self._wa, to=sender, url=url, body=answer + note, image=await self._menu_image())

    async def _send_card(self, sender: str, card: Any) -> None:
        built = await card
        if built is None:
            await self._wa.send_message(to=sender, text=messages.ENTRY_UNAVAILABLE)
            return
        body, url = built
        await send_menu_card(self._wa, to=sender, url=url, body=body, image=await self._menu_image())

    async def _record(self, sender: str) -> None:
        if self._conversation is None:
            return
        try:
            await asyncio.wait_for(self._conversation.record_menu(sender), RECORD_TIMEOUT)
        except Exception as exc:  # the reply never depends on conversation storage
            logger.warning("ordelo_wa: conversation record failed error_type={}", type(exc).__name__)

    async def _menu_image(self) -> str | None:
        image = getattr(self._storefront, "menu_image", None)
        if image is None:
            return None
        try:
            return await image()
        except Exception:
            return None

    async def _shopping_card(self, intent, sender: str) -> tuple[str, str] | None:
        try:
            if intent.postcode_hint and POSTCODE.match(intent.postcode_hint):
                hinted = await self._hinted_link(intent.postcode_hint)
                if hinted:
                    url, note = await self._with_entry(hinted, sender)
                    return messages.WELCOME_HINT.format(postcode=intent.postcode_hint) + note, url
            url, note = await self._with_entry(await self._storefront.link(intent.town_hint), sender)
            if intent.town_hint:
                town = intent.town_hint.replace("-", " ").title()
                return messages.WELCOME_TOWN.format(town=town) + note, url
            return messages.WELCOME + note, url
        except Exception as exc:  # absent/invalid config row or database error
            logger.warning("ordelo_wa: storefront link unavailable error_type={}", type(exc).__name__)
            return None

    async def _location_card(self, pin: Any, sender: str) -> tuple[str, str] | None:
        try:
            postcode = await self._locate(getattr(pin, "latitude", None), getattr(pin, "longitude", None))
            hinted = await self._hinted_link(postcode) if postcode else None
            if hinted:
                url, note = await self._with_entry(hinted, sender)
                return messages.WELCOME_HINT.format(postcode=postcode) + note, url
            url, note = await self._with_entry(await self._storefront.link(None), sender)
            return messages.LOCATION_UNKNOWN_CARD + note, url
        except Exception as exc:
            logger.warning("ordelo_wa: location reply failed error_type={}", type(exc).__name__)
            return None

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

    async def _with_entry(self, url: str, sender: str) -> tuple[str, str]:
        """Add this chat's entry token so the order it leads to gets updates here; on failure, the plain link."""
        token = secrets.token_urlsafe(32)
        try:
            stored = await asyncio.to_thread(lambda: self._s.database_client.rpc(
                "ordelo_wa_entry_create",
                {"p_token_hash": hashlib.sha256(token.encode()).hexdigest(), "p_destination": sender},
            ).execute().data)
        except Exception as exc:
            logger.warning("ordelo_wa: entry link unavailable error_type={}", type(exc).__name__)
            return url, ""
        if stored is not True:
            return url, ""
        return f"{url}&entry={token}", messages.UPDATES_NOTE
