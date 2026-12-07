"""Order-scoped progress on the peer's bound client.

All authority is in service-role RPCs in OrdeloAgent
ordelo_datamodels/notifications/ordelo_wa_progress.sql and, for the S1a saved-details code
(Progress.reply -> ordelo_wa_profile_check_claim), ordelo_datamodels/ordering/ordelo_wa_profile.sql. Outputs are fixed and
never include a private order grant, item, address, code or rider detail.
"""

import asyncio
import hashlib
import re
import secrets
from typing import Any

from loguru import logger

TOKEN = re.compile(r"(?:^|\s)ORDELO-INV-([A-Za-z0-9_-]{43})(?=\s|$)")
ME_TOKEN = re.compile(r"(?:^|\s)ORDELO-ME-([A-Za-z0-9_-]{43})(?=\s|$)")
REFERENCE = re.compile(r"\b[A-Z0-9]{4}-[A-Z]{4}-\d+\b", re.IGNORECASE)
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
STOP_ALL = "Done. You won't get Ordelo marketing messages or order updates from this chat."
STOP_FAILED = "Sorry, we couldn't process STOP just now. Please send STOP again in a minute."
CODE = ("Your Ordelo code is {code}. Type it on the checkout page to use your saved details. "
        "Don't share it: Ordelo will never ask you for this code.")
CODE_REFUSED = "This link has expired or can't be used right now. Go back to the checkout page and try again."
DETAILS_CODE = ("Your Ordelo code for {order} is {code}. Type it on your order page to see your order details here. "
                "Don't share it: Ordelo will never ask you for this code.")
DETAILS_ON = "Order details are on for {order}:\n{details}"


def render(state: dict[str, Any]) -> str:
    label = _LABELS[state["state"]]
    pickup = state.get("pickup")
    if pickup and re.fullmatch(r"[0-2][0-9]:[0-5][0-9]", pickup):
        subject = "Collection" if state["collection"] else "Restaurant pickup"
        label += f" {subject} estimate: {pickup} UK time."
    return f"{state['order_number']} · {label}"


def render_details(details: dict[str, Any] | None) -> str:
    """S3: items, total and the restaurant's phone, for a chat the order-page holder unlocked. Nothing else."""
    if not isinstance(details, dict):
        return ""
    lines = [f"{int(i.get('quantity', 0))} × {str(i.get('name', ''))[:60]}" for i in (details.get("items") or [])[:30]
             if isinstance(i, dict)]
    total = details.get("total")
    if isinstance(total, (int, float)):
        lines.append(f"Total £{total:.2f}")
    if details.get("restaurant") or details.get("phone"):
        lines.append(f"{str(details.get('restaurant') or '')[:60]} {str(details.get('phone') or '')[:20]}".strip())
    return "\n".join(lines)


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
            if intent == "stop":  # bare STOP: marketing and order updates, one transaction (ordelo_wa_consent.sql)
                try:
                    out = await self._rpc("ordelo_wa_dual_stop", p_sender=sender)
                except Exception as exc:
                    logger.warning("ordelo_wa: dual stop failed error_type={}", type(exc).__name__)
                    return STOP_FAILED
                return STOP_ALL if (out or {}).get("result") == "stopped" else STOP_FAILED
            if intent == "stop_updates":  # order-updates-only aliases (ADR-0028)
                await self._rpc("ordelo_wa_stop", p_sender=sender)
                return STOP
            if intent == "saved_details":
                # S1a: the code goes only to this chat, so a forged sender claim never sees it.
                match = ME_TOKEN.search(text)
                if not match:
                    return CODE_REFUSED
                code = f"{secrets.randbelow(10**6):06d}"
                claimed = await self._rpc(
                    "ordelo_wa_profile_check_claim",
                    p_token_hash=hashlib.sha256(match[1].encode()).hexdigest(), p_sender=sender,
                    p_code_hash=hashlib.sha256(code.encode()).hexdigest(),
                )
                return CODE.format(code=code) if claimed else CODE_REFUSED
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
            if intent == "status" or REFERENCE.search(text):
                match = REFERENCE.search(text)
                rows = await self._rpc("ordelo_wa_status", p_sender=sender, p_order_number=match[0].upper() if match else None)
                if not rows:
                    return NO_ACCESS
                parts = [render(row) + ("\n" + render_details(row["details"]) if row.get("details") else "") for row in rows]
                footer = ("Your address and delivery code are on your order page." if any(r.get("details") for r in rows)
                          else "For private details, open your order page.")
                return "\n".join(parts) + "\n" + footer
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

    async def details(self, ticket: str) -> None:
        """S3 wake: send the code for a new check, or the one-time summary after the page verified it."""
        code = f"{secrets.randbelow(10**6):06d}"
        claim = await self._rpc("ordelo_wa_rich_claim", p_ticket=ticket,
                                p_code_hash=hashlib.sha256(code.encode()).hexdigest())
        if not claim:
            return
        if claim.get("kind") == "code":
            text = DETAILS_CODE.format(order=claim["order_number"], code=code)
        else:
            text = DETAILS_ON.format(order=claim["order_number"], details=render_details(claim.get("details")))
        try:
            await self._wa.send_message(to=claim["destination"], text=text)
        except Exception as exc:
            logger.warning("ordelo_wa: details send unconfirmed error_type={}", type(exc).__name__)
        logger.info("ordelo_wa: details order={} kind={}", claim["order_number"], claim.get("kind"))
