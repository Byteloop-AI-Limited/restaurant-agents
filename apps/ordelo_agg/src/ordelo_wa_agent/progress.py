"""Order-scoped progress on the peer's bound client.

All authority is in service-role RPCs in OrdeloAgent
ordelo_datamodels/notifications/ordelo_wa_progress.sql and, for the S1a saved-details code
(Progress.reply -> ordelo_wa_profile_check_claim), ordelo_datamodels/ordering/ordelo_wa_profile.sql. Public progress and
replies are fixed and never include a private order grant, item, address, code or rider detail.

Private releases (ADR-0027), only after the order-page holder typed the code this chat received:
  Progress.details(ticket) -> ordelo_wa_rich_claim (the code, or the one-time summary), then
    ordelo_wa_private_link_claim(ticket, sha256(token)) -> the chat's own full order-page link <storefront>/o/<token>
    ordelo_wa_handover_claim(ticket) -> the delivery handover code, if the current dispatch is assigned or picked up
  Progress.deliver(ticket) -> after a rider_assigned / on_its_way send, ordelo_wa_handover_claim(ticket) (the
    assignment wake; both paths converge on one claim per dispatch).
The raw link token exists only here, for the one send; neither the token, the link nor the code is logged.
"""

import asyncio
import hashlib
import re
import secrets
from typing import Any

from loguru import logger

from ordelo_wa_agent.menu_card import send_url_card

TOKEN = re.compile(r"(?:^|\s)ORDELO-INV-([A-Za-z0-9_-]{43})(?=\s|$)")
ME_TOKEN = re.compile(r"(?:^|\s)ORDELO-ME-([A-Za-z0-9_-]{43})(?=\s|$)")
REFERENCE = re.compile(r"\b[A-Z0-9]{4}-[A-Z]{4}-\d+\b", re.IGNORECASE)
PHONE = re.compile(r"[1-9][0-9]{6,14}")

_LABELS = {
    "awaiting_payment": "Payment is still pending.",
    "waiting_for_restaurant": "Payment authorised. We’re waiting for the restaurant to accept your order.",
    "accepted": "The restaurant has accepted your order.",
    "preparing": "The restaurant is preparing your order.",
    "looking_for_rider": "The restaurant is preparing your order. We’re finding a rider.",
    "rider_assigned": "A rider has been assigned.",
    "on_its_way": "Your order is on its way.",
    "ready_for_collection": "Your order is ready to collect.",
    "delivered": "Your order was delivered.",
    "collected": "Your order was collected.",
    "cancelled": "Your order was cancelled.",
}
# Keys the SQL projection adds (ordelo_wa_progress_state); anything else in a snapshot is never rendered.
_RIDER_CHANGED = {
    "looking_for_rider": "Your rider couldn’t continue, so we’re finding another rider.",
    "rider_assigned": "A new rider has been assigned.",
}
_REASONS = {
    "no_rider": "Your order was cancelled because no rider was available.",
    "restaurant_declined": "The restaurant couldn’t accept your order, so it was cancelled.",
    "not_answered": "The restaurant didn’t confirm your order in time, so it was cancelled.",
}
_PAYMENT = {
    "released": "Your payment hold has been released.",
    "release_pending": "We’re releasing your payment hold.",
    "refund_pending": "We’re arranging your refund.",
    "refunded": "Your payment has been refunded.",
}

UPDATED = "Your order has an update. Check your order page for details."
UNAVAILABLE = "I couldn’t check order updates right now. Please try again or check your private order page."
NO_ACCESS = "I can share progress for orders linked to this chat. Open your order page and choose Get updates on WhatsApp."
STOP = "Done. You won't get order updates from this chat."
STOP_ALL = "Done. You won't get Ordelo marketing messages or order updates from this chat."
STOP_FAILED = "Sorry, we couldn't process STOP just now. Please send STOP again in a minute."
CODE = ("Your Ordelo code is {code}. Type it on the checkout page to use your saved details. "
        "Don't share it: Ordelo will never ask you for this code.")
CODE_REFUSED = "This link has expired or can't be used right now. Go back to the checkout page and try again."
DETAILS_CODE = ("Your Ordelo code for {order} is {code}. Type it on your order page to get your private order link "
                "here. Don't share it: Ordelo will never ask you for this code.")
DETAILS_ON = "Order details are on for {order}:\n{details}"
PRIVATE_LINK = ("Your private order page for {order}.\n"
                "Anyone with this link can see your order and address, so don't forward it. It stops working if you "
                "reply STOP.")
PRIVATE_LINK_BUTTON = "Open order page"
HANDOVER = ("Your delivery code for {order} is {code}. Give it to the rider when your order arrives. "
            "Ordelo will never ask you for it.")
HANDOVER_STATES = ("rider_assigned", "on_its_way")


def render(state: dict[str, Any]) -> str:
    """A state this peer doesn't know yet (SQL applied before the peer) still renders, generically."""
    name = state.get("state")
    label = _LABELS.get(name, UPDATED)
    if state.get("rider_changed") and name in _RIDER_CHANGED:
        label = _RIDER_CHANGED[name]
    if name == "cancelled":
        label = _REASONS.get(state.get("reason"), label)
        if state.get("payment") in _PAYMENT:
            label += " " + _PAYMENT[state["payment"]]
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
    def __init__(self, db: Any, wa: Any, storefront: Any = None) -> None:
        self._db = db
        self._wa = wa
        self._storefront = storefront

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
        if state.get("state") in HANDOVER_STATES:
            await self._handover(ticket)

    async def details(self, ticket: str) -> None:
        """S3 wake: send the code for a new check, or the one-time summary after the page verified it."""
        code = f"{secrets.randbelow(10**6):06d}"
        claim = await self._rpc("ordelo_wa_rich_claim", p_ticket=ticket,
                                p_code_hash=hashlib.sha256(code.encode()).hexdigest())
        if claim:
            if claim.get("kind") == "code":
                text = DETAILS_CODE.format(order=claim["order_number"], code=code)
            else:
                text = DETAILS_ON.format(order=claim["order_number"], details=render_details(claim.get("details")))
            await self._send(claim, text, claim.get("kind"))
            if claim.get("kind") == "code":
                return
        # A verified check (or a retry of its wake): the private link once, then the handover code if eligible.
        await self._private_link(ticket)
        await self._handover(ticket)

    async def _send(self, claim: dict[str, Any], text: str, kind: Any, url: str | None = None) -> None:
        accepted = False
        try:
            if url:  # one URL-button card; the bearer URL is never logged
                await send_url_card(self._wa, to=claim["destination"], url=url, body=text, title=PRIVATE_LINK_BUTTON)
            else:
                await self._wa.send_message(to=claim["destination"], text=text)
            accepted = True
        except Exception as exc:
            logger.warning("ordelo_wa: {} send unconfirmed error_type={}", kind, type(exc).__name__)
        logger.info("ordelo_wa: details order={} kind={} provider_accepted={}", claim["order_number"], kind, accepted)

    async def _private_link(self, ticket: str) -> None:
        if self._storefront is None:
            return
        try:
            base = await self._storefront.base()  # before minting: never a grant without a link to send
        except Exception as exc:
            logger.warning("ordelo_wa: private link skipped, storefront unavailable error_type={}", type(exc).__name__)
            return
        token = secrets.token_urlsafe(32)
        try:
            claim = await self._rpc("ordelo_wa_private_link_claim", p_ticket=ticket,
                                    p_token_hash=hashlib.sha256(token.encode()).hexdigest())
        except Exception as exc:
            logger.warning("ordelo_wa: private link claim failed error_type={}", type(exc).__name__)
            return
        if claim:
            url = f"{base.rstrip('/')}/o/{token}"
            await self._send(claim, PRIVATE_LINK.format(order=claim["order_number"]), "link", url=url)

    async def _handover(self, ticket: str) -> None:
        try:
            claim = await self._rpc("ordelo_wa_handover_claim", p_ticket=ticket)
        except Exception as exc:
            logger.warning("ordelo_wa: handover claim failed error_type={}", type(exc).__name__)
            return
        if claim and re.fullmatch(r"[0-9]{1,8}", str(claim.get("code") or "")):
            await self._send(claim, HANDOVER.format(order=claim["order_number"], code=claim["code"]), "handover")
