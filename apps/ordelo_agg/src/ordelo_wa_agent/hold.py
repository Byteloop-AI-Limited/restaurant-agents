"""Route guarded PyWA updates to the public hold card."""

from collections import OrderedDict
from typing import Any, Callable

from loguru import logger

from ordelo_wa_agent.menu_card import send_menu_card
from ordelo_wa_agent.messages import HOLD_NO_LINK, HOLD_WELCOME, display_name
from ordelo_wa_agent.storefront import Storefront

HOLD_TOWN = "orpington"
HOLD_CAMPAIGN: str | None = "pre-launch-interactions"
COOLDOWN_SECONDS = 10 * 60
MAX_RECENT_SENDERS = 5000


class WhatsAppHold:
    def __init__(self, wa: Any, storefront: Storefront, *, clock: Callable[[], float]):
        self._wa = wa
        self._storefront = storefront
        self._clock = clock
        self._recent: OrderedDict[str, float] = OrderedDict()

    async def matches(self, _client: Any, update: Any) -> bool:
        """PyWA filter for plain messages and card taps."""
        sender = str(getattr(getattr(update, "from_user", None), "wa_id", "") or "")
        return not await self._storefront.is_overwatch(sender)

    async def send(self, sender: str, wa_name: str | None) -> None:
        now = self._clock()
        if self._recent.get(sender, now) > now:
            logger.info("ordelo_wa: hold result=cooldown")
            return
        # Reserve before awaiting so concurrent messages share the same cooldown.
        self._recent[sender] = now + COOLDOWN_SECONDS
        self._recent.move_to_end(sender)
        if len(self._recent) > MAX_RECENT_SENDERS:
            self._recent.popitem(last=False)

        try:
            await self._send_welcome(sender, display_name(wa_name) or "there")
        except Exception as exc:
            logger.warning("ordelo_wa: hold result=error error_type={}", type(exc).__name__)

    async def _send_welcome(self, sender: str, name: str) -> None:
        try:
            url = await self._storefront.link(HOLD_TOWN)
        except Exception as exc:
            await self._wa.send_message(to=sender, text=HOLD_NO_LINK.format(name=name))
            logger.info("ordelo_wa: hold result=text error_type={}", type(exc).__name__)
            return

        try:
            image = await self._storefront.menu_image()
        except Exception as exc:
            logger.warning("ordelo_wa: hold image unavailable error_type={}", type(exc).__name__)
            image = None
        await send_menu_card(self._wa, to=sender, url=url, body=HOLD_WELCOME.format(name=name), image=image)
        logger.info("ordelo_wa: hold result=card")
