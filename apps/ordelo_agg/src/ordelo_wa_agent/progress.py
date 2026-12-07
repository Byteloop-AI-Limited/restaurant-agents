"""Order-scoped progress on the peer's bound client.

All authority is in service-role RPCs in OrdeloAgent
ordelo_datamodels/notifications/ordelo_wa_progress.sql. Outputs are fixed and
never include a private order grant, item, address, code or rider detail.
"""

import asyncio
import hashlib
import re
from typing import Any

from loguru import logger

TOKEN = re.compile(r"(?:^|\s)ORDELO-INV-([A-Za-z0-9_-]{43})(?=\s|$)")
REFERENCE = re.compile(r"\b[A-Z0-9]{4}-[A-Z]{4}-\d+\b", re.IGNORECASE)
QUESTION = re.compile(r"\b(status|where|when|ready|track|progress|address|refund|code|eta|items|rider)\b", re.IGNORECASE)
PHONE = re.compile(r"[1-9][0-9]{6,14}")

_LABELS = {
    "awaiting_payment": "Payment is still pending.",
    "waiting_for_restaurant": "Payment is confirmed. We’re waiting for the restaurant.",
    "preparing": "The restaurant is preparing your order.",
    "rider_assigned": "A rider has been assigned.",
    "on_its_way": "Your order is on its way.",
    "ready_for_collection": "Your order is ready to collect.",
    "delivered": "Your order was delivered.",
    "collected": "Your order was collected.",
    "cancelled": "Your order was cancelled.",
}

UNAVAILABLE = "I couldn’t check order updates right now. Please try again or check your private order page."
NO_ACCESS = "I can share progress for orders linked to this chat. Open your order page and choose Get updates on WhatsApp."
STOP = "Done. You won't get order updates from this chat."


def render(state: dict[str, Any]) -> str:
    label = _LABELS[state["state"]]
    pickup = state.get("pickup")
    if pickup and re.fullmatch(r"[0-2][0-9]:[0-5][0-9]", pickup):
        subject = "Collection" if state["collection"] else "Restaurant pickup"
        label += f" {subject} estimate: {pickup} UK time."
    return f"{state['order_number']} · {label}"


class Progress:
    def __init__(self, db: Any, wa: Any) -> None:
        self._db = db
        self._wa = wa

    async def _rpc(self, name: str, **params: Any) -> Any:
        return await asyncio.to_thread(lambda: self._db.rpc(name, params).execute().data)

    async def reply(self, intent: str, sender: str, text: str) -> str | None:
        if not PHONE.fullmatch(sender):
            return None
        try:
            if intent == "stop":
                await self._rpc("ordelo_wa_stop", p_sender=sender)
                return STOP
            if intent == "invitation":
                match = TOKEN.search(text)
                if not match:
                    return "This update link has expired or already been used. Open your order page for a fresh link."
                state = await self._rpc(
                    "ordelo_wa_redeem_invitation",
                    p_invite_hash=hashlib.sha256(match[1].encode()).hexdigest(), p_sender=sender,
                )
                if not state:
                    return "This update link has expired or already been used. Open your order page for a fresh link."
                return f"Updates are on. Reply STOP to turn them off.\n{render(state)}"
            if REFERENCE.search(text) or QUESTION.search(text):
                match = REFERENCE.search(text)
                rows = await self._rpc("ordelo_wa_status", p_sender=sender, p_order_number=match[0].upper() if match else None)
                if not rows:
                    return NO_ACCESS
                return "\n".join(map(render, rows)) + "\nFor private details, open your order page."
        except Exception as exc:
            logger.warning("ordelo_wa: progress lookup failed error_type={}", type(exc).__name__)
            return UNAVAILABLE
        return None

    async def deliver(self, ticket: str) -> None:
        state = await self._rpc("ordelo_wa_claim", p_ticket=ticket)
        if not state:
            return
        accepted = False
        try:
            await self._wa.send_message(to=state["destination"], text=render(state))
            accepted = True
        except Exception as exc:
            logger.warning("ordelo_wa: provider attempt unconfirmed error_type={}", type(exc).__name__)
        finally:
            await self._rpc("ordelo_wa_finish", p_ticket=ticket, p_accepted=accepted)
        logger.info("ordelo_wa: order={} provider_accepted={}", state["order_number"], accepted)
