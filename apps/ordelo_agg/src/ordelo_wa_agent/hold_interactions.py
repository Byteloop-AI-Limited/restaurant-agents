"""Record held senders via OrdeloAgent ordering/ordelo_wa_hold_interaction.sql."""

import asyncio

from loguru import logger

from ordelo_wa_agent.messages import display_name

RECORD_TIMEOUT = 1.0


class HoldInteractions:
    def __init__(self, database, campaign_key: str):
        self._database = database
        self._campaign_key = campaign_key

    async def record(self, sender: str, wa_name: str | None) -> None:
        try:
            await asyncio.wait_for(asyncio.to_thread(self._record, sender, wa_name), timeout=RECORD_TIMEOUT)
        except Exception as exc:
            logger.warning("ordelo_wa: hold capture result=error error_type={}", type(exc).__name__)

    def _record(self, sender: str, wa_name: str | None) -> None:
        response = self._database.rpc("ordelo_wa_hold_interaction_record", {
            "p_campaign_key": self._campaign_key, "p_sender_phone": sender, "p_wa_name": display_name(wa_name),
        }).execute()
        result = response.data.get("result")
        if result == "allowlist_unavailable":
            logger.warning("ordelo_wa: hold capture result=allowlist_unavailable")
        elif result not in {"recorded", "name_filled", "already_recorded", "overwatch"}:
            logger.warning("ordelo_wa: hold capture result=unexpected_outcome")
