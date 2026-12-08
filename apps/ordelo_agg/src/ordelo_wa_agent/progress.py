"""Order status and ticket claims owned by OrdeloAgent's ordelo_wa_progress.sql.

The peer uses ordelo_wa_status, ordelo_wa_order_event_claim/finish,
ordelo_wa_rich_claim, ordelo_wa_private_link_claim and ordelo_wa_handover_claim; graph.py calls
ordelo_wa_redeem_invitation, ordelo_wa_profile_check_claim, ordelo_wa_stop and ordelo_wa_dual_stop through Progress.rpc.
Each claim resolves the subscription destination and its current chat thread.
"""

import asyncio
import hashlib
import re
import secrets
import time
from datetime import datetime
from typing import Any

from loguru import logger
from pywa.types import Button

from ordelo_wa_agent.timing import PICKUP_ESTIMATE_STATES, WALL_TIME, order_timing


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
NO_ACCESS = "I can share progress for orders linked to this chat. Open your order page and choose Get updates on WhatsApp."
STOP = "Done. You won't get order updates from this chat."
STOP_ALL = "Done. You won't get Ordelo marketing messages or order updates from this chat."
STOP_FAILED = "Sorry, we couldn't process STOP just now. Please send STOP again in a minute."
CODE = ("Your Ordelo code is {code}. Type it on the checkout page to use your saved details. "
        "Don't share it: Ordelo will never ask you for this code.")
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


def render(state: dict[str, Any], *, include_pickup: bool = True) -> str:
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
    if (include_pickup and name in PICKUP_ESTIMATE_STATES
            and isinstance(state.get("collection"), bool) and isinstance(pickup, str) and WALL_TIME.fullmatch(pickup)):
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


def _order_start(claim: dict) -> str:
    return (
        f"This conversation started from an update on order {claim['order_number']}; "
        "the customer's earlier chat is in a closed thread"
    )


class Progress:
    def __init__(self, db: Any, wa: Any, storefront: Any) -> None:
        self.db, self.wa, self.storefront = db, wa, storefront
        # A7: one app-level lock (single worker) serialises order events from claim through finish, so a later
        # version is never processed before an earlier claimed one.
        self._event_lock = asyncio.Lock()

    async def rpc(self, name: str, **params: Any) -> Any:
        return await asyncio.to_thread(lambda: self.db.rpc(name, params).execute().data)

    async def status(self, sender: str, order_number: str | None, *, now: datetime | None = None) -> dict:
        rows = await self.rpc("ordelo_wa_status", p_sender=sender, p_order_number=order_number)
        if not rows:
            return {"message": NO_ACCESS}
        if now is not None:
            orders = []
            for row in rows:
                timing = order_timing(row, now)
                collection = row.get("collection")
                raw_timing = row.get("timing")
                has_pickup_timestamp = isinstance(raw_timing, dict) and raw_timing.get("pickup_at") is not None
                text = render(row, include_pickup=not has_pickup_timestamp)
                if "pickup_at" in timing:
                    subject = "Collection" if collection else "Restaurant pickup"
                    text += f" {subject} estimate: {timing['pickup_at']}."
                    if timing.get("pickup_estimate_status") == "passed":
                        text += " That estimate has passed."
                orders.append({
                    "order_number": row["order_number"],
                    "progress": text,
                    "state": row.get("state") if row.get("state") in _LABELS else None,
                    "mode": ("collection" if collection else "delivery") if isinstance(collection, bool) else None,
                    "timing": timing,
                })
            return {"orders": orders}
        return {"orders": [
            {"order_number": row["order_number"], "progress": render(row),
             "details": render_details(row.get("details"))}
            for row in rows
        ]}

    async def order_event(self, ticket: str, runner: Any) -> None:
        async with self._event_lock:
            handover = await self._order_event(ticket, runner)
        if handover:
            await self._handover(ticket, runner)

    async def _order_event(self, ticket: str, runner: Any) -> bool:
        """Claim, record, send when due and finish one ticket; True when a handover claim should follow."""
        from langchain_core.messages import SystemMessage

        from ordelo_wa_agent.graph import RunContext, button_payload, order_record, retain_orders
        from ordelo_wa_agent.runner import THREAD_ID

        claim = await self.rpc("ordelo_wa_order_event_claim", p_ticket=ticket)
        if not claim or claim.get("result") != "claimed":
            return False
        accepted = False
        handover = False
        thread_id, sender = claim["chat_thread_id"], claim["destination"]
        try:
            if not THREAD_ID.fullmatch(thread_id) or not PHONE.fullmatch(sender):
                return
            async with runner.locked(sender):
                state = await runner.snapshot(thread_id)
                order_number = claim["order_number"]
                orders = dict(state.get("linked_orders") or {})
                version = claim["version"]
                if version <= orders.get(order_number, {}).get("version", 0):
                    return
                milestone = claim["milestone"]
                orders[order_number] = order_record(order_number, milestone, version, claim["subscription_id"])
                text = render({**milestone, "order_number": order_number})
                event_keys = ", ".join(item["event_key"] for item in claim["events"])
                history = f"Order event: {text}" + (f" Recorded events: {event_keys}." if event_keys else "")
                updates = {"linked_orders": orders, "retain_thread": retain_orders(orders)}
                if claim.get("thread_started"):
                    updates["welcomed"] = True
                    history = f"{_order_start(claim)}. {history}"
                context = RunContext(sender, thread_id)
                await runner.run(
                    context, message=SystemMessage(content=history), persist_only=True,
                    state_update_dict=updates,
                )
                if claim["update_due"]:
                    if (state.get("pending_stop") or {}).get("expires", 0) > time.time():
                        text += "\nUse the Yes or No buttons on the stop request to choose whether updates continue."
                    await self.wa.send_message(to=sender, text=text, buttons=[
                        Button(title="Check status",
                               callback_data=button_payload("/OrdeloCheckStatus", order_number=order_number)),
                        Button(title="Stop updates", callback_data=button_payload("/OrdeloOption", label="Stop updates")),
                    ])
                accepted = True
                handover = milestone.get("state") in HANDOVER_STATES
        finally:
            await self.rpc("ordelo_wa_order_event_finish", p_ticket=ticket, p_accepted=accepted)
        return handover

    async def details(self, ticket: str, runner: Any) -> None:
        code = f"{secrets.randbelow(10**6):06d}"
        claim = await self.rpc("ordelo_wa_rich_claim", p_ticket=ticket,
                               p_code_hash=hashlib.sha256(code.encode()).hexdigest())
        if claim:
            if claim["kind"] == "code":
                await self._release(runner, claim, "check_code", code)
                return
            await self._release(runner, claim, "summary", render_details(claim.get("details")))
        try:
            base = await self.storefront.base()
        except Exception as exc:
            logger.warning("ordelo_wa: private link unavailable error_type={}", type(exc).__name__)
        else:
            token = secrets.token_urlsafe(32)
            claim = await self.rpc("ordelo_wa_private_link_claim", p_ticket=ticket,
                                   p_token_hash=hashlib.sha256(token.encode()).hexdigest())
            if claim:
                await self._release(runner, claim, "order_page", f"{base.rstrip('/')}/o/{token}")
        await self._handover(ticket, runner)

    async def _handover(self, ticket: str, runner: Any) -> None:
        claim = await self.rpc("ordelo_wa_handover_claim", p_ticket=ticket)
        if (claim and re.fullmatch(r"[0-9]{1,8}", str(claim.get("code") or ""))):
            await self._release(runner, claim, "handover_code", str(claim["code"]))

    async def _release(self, runner: Any, claim: dict, kind: str, value: str) -> None:
        from langchain_core.messages import SystemMessage

        from ordelo_wa_agent.graph import RunContext, order_record, retain_orders
        from ordelo_wa_agent.runner import THREAD_ID

        thread_id, sender = claim.get("chat_thread_id"), claim.get("destination")
        if not THREAD_ID.fullmatch(thread_id or "") or not PHONE.fullmatch(sender or ""):
            return
        order = claim["order_number"]
        async with runner.locked(sender):
            state = await runner.snapshot(thread_id)
            details = dict(state.get("private_details") or {})
            details[order] = {**details.get(order, {}), kind: value}
            updates = {"private_details": details}
            message = None
            if claim.get("thread_started"):
                updates["welcomed"] = True
                orders = dict(state.get("linked_orders") or {})
                if "milestone" in claim and order not in orders:
                    orders[order] = order_record(order, claim["milestone"])
                    updates.update(linked_orders=orders, retain_thread=retain_orders(orders))
                message = SystemMessage(content=_order_start(claim))
            await runner.run(
                RunContext(sender, thread_id, private_kind=kind, private_order=order), persist_only=True,
                message=message, state_update_dict=updates,
            )
