"""The plain shopping link: <storefront>/town/<slug>?via=wa (owner decision, 6 December 2026).

The storefront base is ordelo_config.RESTAURANT_MENU_APP_URL, the row OrdeloAgent and the restaurant apps
already use for the restaurant-frontend. It is read on demand with a short TTL so a change takes effect
without a redeploy. A blank, absent or non-https value raises ValueError and is never cached.

The link carries no sender, token or identity: anyone who opens it, including someone it was forwarded to,
starts a fresh order. ``via=wa`` only marks the entry for reporting credit (S2); it is not authentication.
"""

import asyncio
import time
from typing import Any, Callable
from urllib.parse import quote, urlsplit

from loguru import logger

CONFIG_KEY = "RESTAURANT_MENU_APP_URL"
OVERWATCH_KEY = "overwatch_list"  # the same allowlist the restaurant apps use for /reset and /debug
IMAGE_KEY = "ORDELO_WA_MENU_IMAGE_URL"  # optional Ordelo-owned image for the menu card; absent -> text card
TTL_SECONDS = 5 * 60
ENTRY_MARKER = "via=wa"


def _validate(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"No config found for {CONFIG_KEY} in ordelo_config")
    value = value.strip().rstrip("/")
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError(f"{CONFIG_KEY} is not a plain https base URL")
    return value


def shopping_link(base: str, town: str | None) -> str:
    path = f"/town/{quote(town, safe='')}" if town else "/town"
    return f"{base}{path}?{ENTRY_MARKER}"


class Storefront:
    def __init__(self, database_client: Any, *, ttl: float = TTL_SECONDS, clock: Callable[[], float] = time.monotonic):
        self._client = database_client
        self._ttl = ttl
        self._clock = clock
        self._cached: tuple[str, float] | None = None
        self._image: tuple[str | None, float] | None = None
        self._overwatch: tuple[frozenset[str], float] | None = None

    def _read(self) -> str:
        response = (self._client.table("ordelo_config").select("config_value")
                    .eq("config_key", CONFIG_KEY).limit(1).execute())
        data = getattr(response, "data", None)
        return _validate(data[0].get("config_value") if data else None)

    async def base(self) -> str:
        now = self._clock()
        if self._cached and self._cached[1] > now:
            return self._cached[0]
        value = await asyncio.to_thread(self._read)
        self._cached = (value, now + self._ttl)
        return value

    def _read_image(self) -> str | None:
        response = (self._client.table("ordelo_config").select("config_value")
                    .eq("config_key", IMAGE_KEY).limit(1).execute())
        data = getattr(response, "data", None)
        value = (data[0].get("config_value") if data else None) or ""
        value = value.strip()
        return value if urlsplit(value).scheme == "https" else None

    async def menu_image(self) -> str | None:
        """The configured https image for the menu card, or None (cached like the base URL)."""
        now = self._clock()
        if self._image and self._image[1] > now:
            return self._image[0]
        value = await asyncio.to_thread(self._read_image)
        self._image = (value, now + self._ttl)
        return value

    def _read_overwatch(self) -> frozenset[str]:
        response = (self._client.table("ordelo_config").select("config_value")
                    .eq("config_key", OVERWATCH_KEY).limit(1).execute())
        data = getattr(response, "data", None)
        value = data[0].get("config_value") if data else None
        if not isinstance(value, str):
            raise ValueError(f"No config found for {OVERWATCH_KEY} in ordelo_config")
        return frozenset(part.strip().lstrip("+") for part in value.split(",") if part.strip().lstrip("+"))

    async def is_overwatch(self, sender: str | None) -> bool:
        """Privileged operator access: False when the allowlist cannot be read (fails closed, never cached)."""
        if not sender:
            return False
        now = self._clock()
        try:
            if not (self._overwatch and self._overwatch[1] > now):
                self._overwatch = (await asyncio.to_thread(self._read_overwatch), now + self._ttl)
        except Exception as exc:
            logger.warning("ordelo_wa: overwatch allowlist unavailable error_type={}", type(exc).__name__)
            return False
        return sender.strip().lstrip("+") in self._overwatch[0]

    async def link(self, town: str | None) -> str:
        return shopping_link(await self.base(), town)

    async def order_finder(self) -> str:
        return f"{await self.base()}/orders/find"
