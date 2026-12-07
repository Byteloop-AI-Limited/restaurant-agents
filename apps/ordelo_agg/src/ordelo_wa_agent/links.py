"""The Ordelo ordering link for one chat turn: storefront base, optional town or postcode hint, chat entry token.

Moved out of inbound.InboundHandler so the conversation graph (graph.py) builds the "Open menu" URL with the same
rules the fixed cards used:
  . base and town path from storefront.Storefront (ordelo_config RESTAURANT_MENU_APP_URL)
  . S6: a typed postcode, or a location pin resolved by location.postcode_for, becomes an opaque 2-hour hint
    (OrdeloAgent ordering/ordelo_wa_hint.sql, ordelo_wa_hint_create); the postcode never goes in the URL or a log
  . chat-started updates: an opaque entry token for this chat (ordering/ordelo_wa_entry.sql, ordelo_wa_entry_create);
    the first ?via=wa checkout it leads to claims it. Without a stored entry the plain link is used.
  Functions/Classes
    . OrderingLink - the URL plus what it carries (town, postcode, location_unknown, updates note)
    . OrderingLinks.build - one link for (sender, town, postcode, pin); None when the storefront base is unavailable
    . OrderingLinks.with_entry - add this chat's entry token to a URL"""

import asyncio
import hashlib
import secrets
from dataclasses import dataclass
from typing import Any, Callable

from loguru import logger

from ordelo_wa_agent import messages
from ordelo_wa_agent.location import POSTCODE, postcode_for


@dataclass(frozen=True)
class OrderingLink:
    url: str
    town: str | None = None
    postcode: str | None = None
    location_unknown: bool = False
    note: str = ""

    def menu_line(self) -> str:
        """The fixed sentence that tells the customer what the button does for this link."""
        if self.postcode:
            return messages.MENU_HINT.format(postcode=self.postcode)
        if self.location_unknown:
            return messages.LOCATION_UNKNOWN_CARD
        if self.town:
            return messages.MENU_TOWN.format(town=self.town.replace("-", " ").title())
        return messages.MENU


class OrderingLinks:
    def __init__(self, settings: Any, storefront: Any, locate: Callable[..., Any] = postcode_for) -> None:
        self._s = settings
        self._storefront = storefront
        self.locate = locate

    async def build(self, sender: str, *, thread_id: str, town: str | None = None, postcode: str | None = None,
                    pin: Any = None) -> OrderingLink | None:
        try:
            location_unknown = False
            if pin is not None and not postcode:
                postcode = await self.locate(getattr(pin, "latitude", None), getattr(pin, "longitude", None))
                location_unknown = postcode is None
            if postcode and POSTCODE.match(postcode):
                hinted = await self._hinted_link(postcode)
                if hinted:
                    url, note = await self.with_entry(hinted, sender, thread_id)
                    return OrderingLink(url, postcode=postcode, note=note)
            url, note = await self.with_entry(await self._storefront.link(None if pin is not None else town), sender, thread_id)
            return OrderingLink(url, town=None if pin is not None else town, location_unknown=location_unknown, note=note)
        except Exception as exc:  # absent/invalid config row or database error
            logger.warning("ordelo_wa: storefront link unavailable error_type={}", type(exc).__name__)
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

    async def with_entry(self, url: str, sender: str, thread_id: str) -> tuple[str, str]:
        """Add this chat's entry token so the order it leads to gets updates here; on failure, the plain link."""
        token = secrets.token_urlsafe(32)
        try:
            stored = await asyncio.to_thread(lambda: self._s.database_client.rpc(
                "ordelo_wa_entry_create",
                {"p_token_hash": hashlib.sha256(token.encode()).hexdigest(), "p_destination": sender,
                 "p_chat_thread_id": thread_id},
            ).execute().data)
        except Exception as exc:
            logger.warning("ordelo_wa: entry link unavailable error_type={}", type(exc).__name__)
            return url, ""
        if stored is not True:
            return url, ""
        return f"{url}&entry={token}", messages.UPDATES_NOTE
