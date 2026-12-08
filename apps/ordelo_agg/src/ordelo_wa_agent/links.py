"""Build attributed shopping URLs from a resolved storefront destination."""

import asyncio
import hashlib
import secrets
from dataclasses import dataclass
from typing import Any, Callable, Literal

from loguru import logger

from ordelo_wa_agent import messages
from ordelo_wa_agent.discovery import CatalogueTown
from ordelo_wa_agent.location import POSTCODE, postcode_for


@dataclass(frozen=True)
class OrderingLink:
    url: str
    destination: Literal["town", "picker", "hint", "postcode_picker"]
    town: CatalogueTown | None = None
    note: str = ""

    def menu_line(self) -> str:
        if self.destination == "town":
            return messages.MENU_TOWN.format(town=self.town.display_name)
        return {"hint": messages.MENU_HINT, "postcode_picker": messages.LOCATION_UNKNOWN_CARD,
                "picker": messages.MENU}[self.destination]


class OrderingLinks:
    def __init__(self, settings: Any, storefront: Any, locate: Callable[..., Any] = postcode_for) -> None:
        self._s = settings
        self._storefront = storefront
        self.locate = locate

    async def build(self, sender: str, *, town: CatalogueTown | None = None,
                    hint: str | None = None, postcode_picker: bool = False) -> OrderingLink | None:
        if hint:
            destination = "hint"
        elif town:
            destination = "town"
        else:
            destination = "postcode_picker" if postcode_picker else "picker"
        try:
            url = await self._storefront.link(town.town_slug if town else None)
            if hint:
                url = f"{url}&hint={hint}"
            url, note = await self.with_entry(url, sender)
            return OrderingLink(url, destination, town, note)
        except Exception as exc:
            logger.warning("ordelo_wa: storefront link unavailable error_type={}", type(exc).__name__)
            return None

    async def create_hint(self, postcode: str | None) -> str | None:
        if not postcode or not POSTCODE.fullmatch(postcode):
            return None
        token = secrets.token_urlsafe(32)
        try:
            stored = await asyncio.to_thread(lambda: self._s.database_client.rpc(
                "ordelo_wa_hint_create",
                {"p_token_hash": hashlib.sha256(token.encode()).hexdigest(), "p_postcode": postcode},
            ).execute().data)
        except Exception as exc:
            logger.warning("ordelo_wa: postcode hint unavailable error_type={}", type(exc).__name__)
            return None
        return token if stored is True else None

    async def with_entry(self, url: str, sender: str) -> tuple[str, str]:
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
