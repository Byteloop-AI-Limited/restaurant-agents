"""Order status, payment receipts, order events, and rider-location wakes over OrdeloAgent RPCs.
    . RPCs (OrdeloAgent ordelo_datamodels/notifications/ordelo_wa_progress.sql): ordelo_wa_status,
      ordelo_wa_order_event_claim/finish, ordelo_wa_rich_claim, ordelo_wa_private_link_claim,
      ordelo_wa_handover_claim; graph.py calls ordelo_wa_redeem_invitation (with its 'receipt' key),
      ordelo_wa_profile_check_claim, ordelo_wa_stop and ordelo_wa_dual_stop through Progress.rpc, and
      ordelo_wa_marketing_withdraw through Progress.withdraw_marketing. That marketing-only RPC is defined in
      OrdeloAgent ordelo_datamodels/notifications/ordelo_wa_consent.sql: it suppresses Ordelo marketing and invalidates
      a pending marketing Yes/No prompt, and never touches order subscriptions (retire-stop-plan.md section 2).
    . RPC (OrdeloAgent notifications/ordelo_wa_receipt.sql): ordelo_wa_receipt_claim, at most once per order.
      A customer's later request uses ordelo_wa_receipt_resend (support_tools.resend_receipt), with no limit.
    . Each claim resolves the subscription destination and its current chat thread (never a Python phone lookup).
    . label() and render() are the owner wording table: the facts for the event SystemMessage and the fallback text.
      Delivery says "preparing" only from rider_assigned (the kitchen waits for a rider, ADR 0015); accepted and
      looking_for_rider say a rider is being assigned and give no time; a delivery pickup time is phrased as the
      rider collecting from the restaurant (RIDER_PICKUP); collection is preparing from accepted.
      The event SystemMessage asks the model to send label() unchanged, so the wording table is what customers read.
      Track order appears only on the payment receipt (owner Q6); nothing sent carries a STOP instruction.
  Order event flow (Progress.order_event, plan agent-run-order-events.md P2):
    . The claim may include restaurant_name and restaurant_phone for collection update contact wording.
    . After a ready collection update returns, mark the linked order released and recompute retention.
    . A wake first waits EVENT_SETTLE (4 s): the claim snapshots the current milestone, so a burst of writes (accept,
      then its pickup time) sends one update and the later ticket claims as not due.
    . The app-wide _event_lock covers only the ticket claim, so no customer waits on another's model call.
    . Under runner.locked(sender): version guard (a late or replayed version changes nothing), linked-order
      record and order page, then the payment receipt on the first paid claim (sent directly through a
      ThreadedSender with Track order, reply_to_msg_id/order_number stored, receipt SystemMessage).
      A receipt claim RPC error skips the receipt; a receipt send that raises ends the ticket unconfirmed.
    . update_due: an agent run with only update_customer bound (graph.py). No send attempted -> one fallback label()
      send, recorded. A rider_assigned / on_its_way update whose dispatch-scoped ordelo_wa_handover_claim returns this
      chat's code is the same agent run: the wording carries the code (HANDOVER_INLINE / HANDOVER_NEW_RIDER), the
      event SystemMessage adds DELIVERY_CODE_FACT, and the ThreadedSender appends the code line if the model drops it.
      The agent sees the delivery code and may repeat it later (owner, 17 Dec 2026).
    . Late handover (_handover -> _release, kind handover_code): also an agent event run with the HANDOVER wording
      and DELIVERY_CODE_FACT; fixed fallback when no send was attempted. The code is not kept in private_details.
    . An attempted send that raised -> no fallback, ticket unconfirmed (ADR 0006, owner Q1).
    . Not due: persist_only record, the model does not run (Q7).
    . Phase 4: a claim whose events include rider_instructions_acknowledged sends one fixed line quoting that order's
      receipt (once per event_key, state.instruction_acks, even when the version guard then ends the ticket).
    . Terminal milestone: after the update, order_number/reply_to_msg_id are released when they name this order.
    . finish(accepted) is True when a send returned (or for a not-due record); it always runs in finally.
  Functions/Classes
    . label, render, render_receipt, print_hint, order_page, render_details, _wall, _order_start
    . Progress (rpc, status, order_event, rider_location, _order_event, order_page_url, details, _handover, _release)
"""

import asyncio
import hashlib
import re
import secrets
from datetime import datetime
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from loguru import logger

from ordelo_wa_agent.menu_card import send_url_card
from ordelo_wa_agent.send import quote_for
from ordelo_wa_agent.timing import PICKUP_ESTIMATE_STATES, WALL_TIME, order_timing


PHONE = re.compile(r"[1-9][0-9]{6,14}")
TOWN_SLUG = re.compile(r"[a-z0-9-]+")

_LABELS = {
    "pending": "Payment is still pending.",
    "not_completed": "The payment wasn’t completed, so you haven’t been charged.",
    "waiting_for_restaurant": "Waiting for the restaurant to accept your order.",
    "accepted": "The restaurant has accepted your order. We're assigning a rider and will keep you updated.",
    "preparing": "The restaurant is preparing your food.",
    "looking_for_rider": "The restaurant has accepted your order. We're assigning a rider and will keep you updated.",
    "rider_assigned": "A rider has been assigned and the restaurant is preparing your food.",
    "on_its_way": "Your rider has picked up your order and will be with you shortly.",
    "ready_for_collection": "Your order is ready to collect.",
    "delivered": "Your order was delivered.",
    "collected": "Your order was collected.",
    "cancelled": "Your order was cancelled.",
}
# Owner wording table (plans/ordelo-wa-conversation/in-progress-chat-fixes.md, fix 2, revised 8 Dec 2026). A delivery
# kitchen starts cooking only once a rider is assigned (OrdeloAgent ADR 0015), so "preparing" is said for delivery
# from rider_assigned; accepted/looking_for_rider say a rider is being assigned. A collection order in the kitchen
# is preparing from accepted. Once a rider is assigned (or the kitchen is preparing) a delivery pickup time adds
# RIDER_PICKUP, naming who collects from where (owner, 8 Dec 2026); accepted/looking_for_rider show no time.
# Collection gets READY_AT instead.
READY_AT = "Your order will be ready to collect at {time}."
CALL_RESTAURANT = " For any further updates, please call {name} on {phone}."
CONTACT_RESTAURANT = " For any further updates, please contact the restaurant."
RIDER_PICKUP = " The rider will collect it from the restaurant at {time}."
_RIDER_PICKUP_STATES = ("preparing", "rider_assigned")
_KITCHEN_STATES = ("accepted", "preparing")
_RIDER_CHANGED = {"rider_assigned": "A new rider has been assigned."}
_REASONS = {
    "no_rider": "Your order was cancelled because no rider was available.",
    "restaurant_declined": "The restaurant couldn’t accept your order, so it was cancelled.",
    "not_answered": "The restaurant didn’t confirm your order in time, so it was cancelled.",
    "cancelled_by_restaurant": "The restaurant cancelled your order.",
}
PAYMENT_STATE_WORDS = {
    "pending": "Payment is still pending.",
    "not_completed": "The payment wasn’t completed, so you haven’t been charged.",
    "authorised": "A hold is placed on your card; you are charged when the order is picked up or collected.",
    "captured": "Your payment has been taken.",
    "release_pending": "We’re releasing your payment hold.",
    "released": "Your payment hold has been released.",
    "refund_pending": "We’re arranging your refund.",
    "refunded": "Your payment has been refunded.",
}
_PAYMENT = {
    "released": "Your payment hold has been released.",
    "release_pending": "We’re releasing your payment hold.",
    "refund_pending": "We’re arranging your refund.",
    "refunded": "Your payment has been refunded.",
}

EVENT_SETTLE = 4  # seconds a wake waits before claiming, so one accept sends one update (owner, 8 Dec 2026)
HANDOVER_RETRY_DELAYS = (0.5, 1, 2, 4, 8, 16, 32)  # bounded while an assignment ticket finishes
UPDATED = "Your order has an update. Check your order page for details."
TRACK_BUTTON = "Track order"
RECEIPT_BUTTON = "View receipt"  # a receipt sent again on request; the order may already be finished
PRINT_BUTTON = "Print or save PDF"  # the button's label on the order page (restaurant-frontend OrderPage.tsx)
_CHARGED = {"captured", "refund_pending", "refunded"}
NO_ACCESS = "I can share progress for orders linked to this chat. Open your order page and choose Get updates on WhatsApp."
STOP = "Done. You won't get order updates from this chat."
STOP_ALL = "Done. You won't get Ordelo marketing messages or order updates from this chat."
STOP_MARKETING = "Done - no more offers from Ordelo. Your order updates carry on as normal."
STOP_CLARIFY = ("Would you like me to stop offers from Ordelo, stop updates for your order, or stop all messages? "
                "Just tell me which.")
STOP_FAILED = "Sorry, I couldn't update your message preferences just now. Please try again in a minute."
CODE = ("Your Ordelo code is {code}. Type it on the checkout page to use your saved details. "
        "Don't share it: Ordelo will never ask you for this code.")
DETAILS_CODE = ("Your Ordelo code for {order} is {code}. Type it on your order page to get your private order link "
                "here. Don't share it: Ordelo will never ask you for this code.")
DETAILS_ON = "Order details are on for {order}:\n{details}"
PRIVATE_LINK = ("Your private order page for {order}.\n"
                "Anyone with this link can see your order and address, so don't forward it. If it reached the wrong "
                "chat, ask here.")
PRIVATE_LINK_BUTTON = "Open order page"
HANDOVER = ("Your delivery code for {order} is {code}. Give it to the rider when your order arrives. "
            "Ordelo will never ask you for it.")
HANDOVER_INLINE = " Your delivery code is {code}: give it to the rider when your order arrives. Ordelo will never ask you for it."
HANDOVER_NEW_RIDER = "A new rider has been assigned. Your delivery code is still {code}: give it to the rider when your order arrives."
HANDOVER_STATES = ("rider_assigned", "on_its_way")
# The event SystemMessage fact that lets the agent answer "what's my code?" later from its own history.
DELIVERY_CODE_FACT = ("Delivery code for {order}: {code}. The customer gives it to the rider when the order arrives;"
                      " if they ask for it later, repeat it exactly.")


INSTRUCTIONS_ACKNOWLEDGED = "rider_instructions_acknowledged"
INSTRUCTIONS_SEEN = "Your rider has seen your updated delivery instructions."


def label(state: dict[str, Any], *, pickup: str | None = None, previous: dict | None = None) -> str:
    """The customer sentence for one milestone. pickup is an already formatted time ("18:40 UK time")."""
    if (previous and state.get("state") == previous.get("state") == "cancelled"
            and state.get("payment") != previous.get("payment") and state.get("payment") in _PAYMENT
            and {k: v for k, v in state.items() if k != "payment"}
            == {k: v for k, v in previous.items() if k != "payment"}):
        return _PAYMENT[state["payment"]]
    name = state.get("state")
    text = _LABELS.get(name, UPDATED)
    if name == "accepted" and state.get("collection") is True:
        text = _LABELS["preparing"]
    if state.get("rider_changed") and name in _RIDER_CHANGED:
        text = _RIDER_CHANGED[name]
    if name == "cancelled":
        text = _REASONS.get(state.get("reason"), text)
        if state.get("payment") in _PAYMENT:
            text += " " + _PAYMENT[state["payment"]]
    if pickup and name in PICKUP_ESTIMATE_STATES | set(_KITCHEN_STATES) and isinstance(state.get("collection"), bool):
        if state["collection"]:
            text = READY_AT.format(time=pickup) if name in _KITCHEN_STATES else text
        elif name in _RIDER_PICKUP_STATES:
            text += RIDER_PICKUP.format(time=pickup)
    return text


def render(state: dict[str, Any]) -> str:
    """A state this peer doesn't know yet (SQL applied before the peer) still renders, generically.
    The milestone's pickup is a London wall-clock "HH:MM" from the SQL projection."""
    return f"{state['order_number']} · {label(state, pickup=_wall(state))}"


def _receipt_date(value: Any) -> str | None:
    """'21 December 2026 at 19:14' in UK time, or None."""
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/London"))
    except ValueError:
        return None
    return f"{when.day} {when:%B %Y at %H:%M}"


def render_receipt(receipt: dict[str, Any]) -> str:
    """Render only the receipt fields already authorised by the database claim."""
    from restaurant_agent_runtime.services.order_management.food_order_reciept import _format_order_item_lines

    lines = [f"Order {receipt['order_number']}", str(receipt.get("restaurant") or "Restaurant"),
             str(receipt.get("mode") or "").capitalize()]
    if receipt.get("kind") == "full":
        lines.extend(_format_order_item_lines(receipt.get("items") or []))
        for key, title in (("service_charge", "Service charge"), ("delivery_fee", "Delivery fee"),
                           ("small_order_fee", "Small order fee")):
            if receipt.get(key) is not None:
                lines.append(f"{title}: £{float(receipt[key]):.2f}")
        if receipt.get("final_order_value") is not None:
            # payment_state and paid_at come only with a receipt the customer asked for again (ordelo_wa_receipt_resend).
            charged = receipt.get("payment_state") in _CHARGED
            lines.append(f"{'Amount paid' if charged else 'Payment received (hold placed)'}: "
                         f"£{float(receipt['final_order_value']):.2f}")
        if paid_on := _receipt_date(receipt.get("paid_at")):
            lines.append(f"Date paid: {paid_on}")
    else:
        lines.append(label({"state": receipt.get("state")}))
    return "\n".join(lines)


def print_hint(receipt: dict[str, Any], *, button: bool) -> str:
    """How to print the receipt from the order page. The names are the page's own (restaurant-frontend OrderPage.tsx):
    the section is "Receipt" once the card is charged and "Order summary" while it is only held."""
    section = "Receipt" if receipt.get("payment_state") in _CHARGED else "Order summary"
    opening = f"tap *{RECEIPT_BUTTON}*" if button else "open the link below"
    return f"To print it or save it as a PDF, {opening}, then tap *{PRINT_BUTTON}* in the {section} section."


def order_page(base: str, town: str, order_number: str) -> str:
    """The order status page the customer lands on after checkout (restaurant-frontend /town/{town}/orders/{n})."""
    return f"{base.rstrip('/')}/town/{quote(town, safe='')}/orders/{quote(order_number, safe='')}"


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


def restaurant_contact(details: Any, public_phone: Any = None) -> dict[str, str] | None:
    """The restaurant's phone for the model: unlocked order details first, else restaurant_master.public_phone
    (ordelo_wa_status restaurant_phone); never guessed."""
    for phone, name in ((details.get("phone"), details.get("restaurant")) if isinstance(details, dict) else (None, None),
                        (public_phone, None)):
        if isinstance(phone, str):
            phone = phone.strip()
            if len(phone) <= 20 and re.fullmatch(r"\+?[\d ()-]+", phone) and sum(c.isdigit() for c in phone) >= 7:
                return {"restaurant": str(name or "")[:60], "phone": phone}
    return None


def collection_contact(claim: dict) -> str:
    """Use the claim's validated public phone, or the generic contact sentence."""
    contact = restaurant_contact(None, claim.get("restaurant_phone"))
    if not contact:
        return CONTACT_RESTAURANT
    name = str(claim.get("restaurant_name") or "").strip()[:60] or "the restaurant"
    return CALL_RESTAURANT.format(name=name, phone=contact["phone"])


def releases_collection(milestone: dict, text: str) -> bool:
    """Only the ready message or the actual rendered ready-at sentence releases."""
    state = milestone.get("state")
    return milestone.get("collection") is True and (
        state == "ready_for_collection" or
        (state in _KITCHEN_STATES and text == READY_AT.format(time=_wall(milestone)))
    )


AUTHORISED_AFTER_HANDOVER = ("The hold on your card covers this order and the final charge is being processed; "
                             "you won’t be charged twice.")


def payment_wording(payment: str, state: Any) -> str:
    """Wording for the payment state; an authorised hold after pickup, delivery or collection never says "charged at pickup"."""
    if payment == "authorised" and state in ("on_its_way", "delivered", "collected"):
        return AUTHORISED_AFTER_HANDOVER
    return PAYMENT_STATE_WORDS[payment]


def mode_is_delivery(collection: Any) -> bool:
    return collection is False


def _claimed_code(claim: Any, sender: str, order_number: str, thread_id: str) -> str:
    """The delivery code from an ordelo_wa_handover_claim result, or "" unless it is a handover for this exact
    destination, order and chat thread."""
    if not isinstance(claim, dict) or claim.get("kind") != "handover":
        return ""
    code = str(claim.get("code") or "")
    if (re.fullmatch(r"[0-9]{1,8}", code) and claim.get("destination") == sender
            and claim.get("order_number") == order_number and claim.get("chat_thread_id") == thread_id):
        return code
    return ""


def _wall(state: dict[str, Any]) -> str | None:
    pickup = state.get("pickup")
    return f"{pickup} UK time" if isinstance(pickup, str) and WALL_TIME.fullmatch(pickup) else None


def _order_start(claim: dict, receipt_text: str | None = None, page: str | None = None, *, paid: bool = False) -> str:
    if paid:
        result = ("This chat starts from a paid order. "
                  f"This conversation started from an update on order {claim['order_number']}; "
                  "the customer's earlier chat is in a closed thread.")
        if receipt_text:
            result += (f" The customer was sent this receipt:\n{receipt_text}"
                       + (f"\nTrack order page: {page}" if page else ""))
        return result
    return (
        f"This conversation started from an update on order {claim['order_number']}; "
        "the customer's earlier chat is in a closed thread"
    )


class _StatusResult(dict):
    """Public status payload with internal effective milestones for checkpoint reconciliation."""

    def __init__(self, payload, rows):
        super().__init__(payload)
        keys = ("state", "reason", "payment", "collection", "pickup", "rider", "rider_changed")
        self.milestones = {row["order_number"]: {key: row[key] for key in keys if key in row} for row in rows}


class Progress:
    def __init__(self, db: Any, wa: Any, storefront: Any) -> None:
        self.db, self.wa, self.storefront = db, wa, storefront
        # A7 (narrowed in P2): one app-level lock (single worker) serialises ticket claims only. The version guard,
        # receipt, model run and sends run under the conversation's sender lock, so a later version that overtakes an
        # earlier one makes the earlier one a no-op (finished unconfirmed, nothing sent).
        self._event_lock = asyncio.Lock()

    async def rpc(self, name: str, **params: Any) -> Any:
        return await asyncio.to_thread(lambda: self.db.rpc(name, params).execute().data)

    async def withdraw_marketing(self, sender: str) -> bool:
        """Withdraw Ordelo marketing for the sender via ordelo_wa_marketing_withdraw (OrdeloAgent
        ordelo_datamodels/notifications/ordelo_wa_consent.sql). Order subscriptions are untouched. Returns the RPC's
        `already` flag and raises RuntimeError unless it answered {result: 'withdrawn'}, so callers acknowledge
        only after the write succeeded."""
        result = await self.rpc("ordelo_wa_marketing_withdraw", p_sender=sender)
        if not isinstance(result, dict) or result.get("result") != "withdrawn":
            raise RuntimeError("Marketing withdrawal was not applied")
        return bool(result.get("already"))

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
                # A dated pickup instant wins over the milestone's wall-clock time; an invalid one shows no time.
                reply = label(row, pickup=timing.get("pickup_at") if has_pickup_timestamp else _wall(row))
                contact = restaurant_contact(row.get("details"), row.get("restaurant_phone"))
                payment = row.get("payment_state")
                orders.append({
                    "order_number": row["order_number"],
                    "progress": f"{row['order_number']} · {reply}",
                    "reply": reply,
                    "state": row.get("state") if row.get("state") in _LABELS else None,
                    "mode": ("collection" if collection else "delivery") if isinstance(collection, bool) else None,
                    "timing": timing,
                    **({"payment": {"state": payment, "wording": payment_wording(payment, row.get("state"))}}
                       if payment in PAYMENT_STATE_WORDS else {}),
                    **({"rider_pickup": "unknown"} if mode_is_delivery(collection) and "rider_picked_up_at" not in timing
                       and row.get("state") == "on_its_way"
                       else {}),
                    **({"restaurant_contact": contact} if contact else {}),
                })
            return _StatusResult({"orders": orders}, rows)
        return {"orders": [
            {"order_number": row["order_number"], "progress": render(row),
             "details": render_details(row.get("details"))}
            for row in rows
        ]}

    async def order_event(self, ticket: str, runner: Any) -> None:
        """Settle, then claim under the app lock; serialize each conversation independently. The claim snapshots the
        milestone at claim time, so waiting EVENT_SETTLE seconds first folds a burst of writes (accept, then its pickup
        time two seconds later) into one update; the later ticket then claims as not due."""
        if EVENT_SETTLE:
            await asyncio.sleep(EVENT_SETTLE)
        async with self._event_lock:
            claim = await self.rpc("ordelo_wa_order_event_claim", p_ticket=ticket)
        if not claim or claim.get("result") != "claimed":
            return
        handover = await self._order_event(ticket, runner, claim)
        if handover:
            await self._handover(ticket, runner)

    async def rider_location(self, ticket: str, runner: Any) -> None:
        """Claim a fulfilled pin once, send it while holding its chat lock, note a success, then finish the ticket."""
        try:
            claim = await self.rpc("ordelo_wa_rider_location_claim", p_ticket=ticket)
            if not isinstance(claim, dict) or claim.get("result") != "claimed":
                return
            from langchain_core.messages import AIMessage
            from ordelo_wa_agent.graph import RunContext
            from ordelo_wa_agent.rider_location import deliver_pin, pin_name, pin_note
            from ordelo_wa_agent.runner import THREAD_ID
            from ordelo_wa_agent.send import ThreadedSender

            destination, thread_id = claim.get("destination"), claim.get("chat_thread_id")
            if not isinstance(destination, str) or not THREAD_ID.fullmatch(str(thread_id)):
                return
            sent = False
            async with runner.locked(destination):
                state = await runner.snapshot(thread_id)
                claim["reply_to_message_id"] = quote_for(state, claim.get("order_number"))
                sent = await deliver_pin(claim, ThreadedSender(self.wa, state))
                details = pin_name(claim)
                if sent and details:
                    _, taken_at, _ = details
                    pins = dict(state.get("rider_pins") or {})
                    pins[claim["order_number"]] = str(claim["observed_at"])
                    await runner.run(
                        RunContext(destination, thread_id), persist_only=True,
                        message=AIMessage(content=pin_note(taken_at)),
                        state_update_dict={"rider_pins": pins},
                    )
            await self.rpc("ordelo_wa_rider_location_finish", p_ticket=ticket, p_sent=sent)
        except Exception as exc:
            logger.warning("ordelo_wa: rider location wake failed error_type={}", type(exc).__name__)

    async def _order_event(self, ticket: str, runner: Any, claim: dict) -> bool:
        from langchain_core.messages import SystemMessage
        from ordelo_wa_agent.graph import TERMINAL, RunContext, freeze_milestone, order_record, retain_orders
        from ordelo_wa_agent.messages import display_name
        from ordelo_wa_agent.runner import THREAD_ID
        from ordelo_wa_agent.send import ThreadedSender

        accepted = False
        handover = False
        thread_id, sender = claim["chat_thread_id"], claim["destination"]
        try:
            if not THREAD_ID.fullmatch(thread_id or "") or not PHONE.fullmatch(sender or ""):
                return False
            async with runner.locked(sender):
                state = await runner.snapshot(thread_id)
                order_number = claim["order_number"]
                orders = dict(state.get("linked_orders") or {})
                version = claim["version"]
                if version <= orders.get(order_number, {}).get("version", 0):
                    await self._instructions_seen(runner, claim, state, sender, thread_id)
                    return False
                incoming = claim["milestone"]
                prior_record = orders.get(order_number, {})
                previous_milestone = prior_record.get("milestone")
                milestone = freeze_milestone(previous_milestone or {}, incoming)
                released = prior_record.get("flags", {}).get("released", False)
                orders[order_number] = order_record(order_number, milestone, version, claim["subscription_id"],
                                                    released=released)
                updates = {"linked_orders": orders, "retain_thread": retain_orders(orders)}
                # Persist before any receipt, handover claim or provider send, including ambiguous failures.
                await runner.run(RunContext(sender, thread_id), persist_only=True, state_update_dict=updates)
                if await self._instructions_seen(runner, claim, state, sender, thread_id):
                    state = await runner.snapshot(thread_id)
                if (previous_milestone and previous_milestone.get("state") in TERMINAL
                        and (incoming.get("state") not in TERMINAL
                             or (milestone == previous_milestone and incoming != milestone))):
                    accepted = True
                    return False  # frozen progress must never reopen the chat or send a regression
                pages = dict(state.get("order_pages") or {})
                if order_number not in pages and (url := await self.order_page_url(claim)):
                    pages[order_number] = url
                    updates["order_pages"] = pages
                paid_start = bool(claim.get("thread_started") and milestone.get("state")
                                  and milestone["state"] != "awaiting_payment")
                if claim.get("thread_started"):
                    updates["welcomed"] = True
                if paid_start:
                    previous_name = None
                    if claim.get("previous_thread_id"):
                        try:
                            previous = await runner.snapshot(claim["previous_thread_id"])
                            previous_name = display_name(previous.get("wa_name"))
                        except Exception as exc:
                            logger.warning("ordelo_wa: previous thread name unavailable error_type={}", type(exc).__name__)
                    if name := previous_name or display_name(claim.get("customer_name")):
                        updates["wa_name"] = name
                receipt_text = None
                try:
                    receipt = await self.rpc("ordelo_wa_receipt_claim", p_ticket=ticket)
                except Exception as exc:  # nothing was claimed or sent; the update still goes
                    logger.warning("ordelo_wa: receipt claim failed error_type={}", type(exc).__name__)
                    receipt = None
                if isinstance(receipt, dict) and receipt.get("result") == "claimed":
                    receipt_text = render_receipt(receipt)
                    receipt_sender = ThreadedSender(self.wa, state)
                    try:
                        if pages.get(order_number) and orders[order_number]["flags"]["open"]:
                            sent = await send_url_card(receipt_sender, to=sender, url=pages[order_number],
                                                       body=receipt_text, title=TRACK_BUTTON)
                        else:
                            sent = await receipt_sender.send_message(to=sender, text=receipt_text)
                    except Exception as exc:  # ambiguous attempt (ADR 0006): no update follows, unconfirmed
                        logger.warning("ordelo_wa: receipt send refused or failed order={} error_type={}",
                                       order_number, type(exc).__name__)
                        return False
                    updates.update(order_number=order_number, reply_to_msg_id=getattr(sent, "id", None))
                    await runner.run(RunContext(sender, thread_id), persist_only=True,
                                     message=SystemMessage(content=f"Payment receipt sent: {receipt_text}"),
                                     state_update_dict=updates)
                    state = {**state, **updates}
                    updates = {}
                open_count = sum(1 for order in orders.values() if order["flags"]["open"])
                text = label(milestone, pickup=_wall(milestone), previous=previous_milestone)
                release = releases_collection(milestone, text)
                if release:
                    text += collection_contact(claim)
                if open_count > 1:
                    text = f"{order_number} · {text}"
                code_claim = None
                if claim["update_due"] and milestone.get("state") in HANDOVER_STATES:
                    dispatch = (milestone.get("rider") if milestone.get("state") == "rider_assigned"
                                else claim.get("dispatch_id"))
                    if dispatch is not None:
                        code_claim = await self.rpc("ordelo_wa_handover_claim", p_ticket=ticket,
                                                    p_dispatch_id=str(dispatch))
                code = _claimed_code(code_claim, sender, order_number, thread_id)
                if code:
                    # Owner, 17 Dec 2026: the agent sees the customer's delivery code, writes this update with it and
                    # can repeat it when asked later (supersedes ADR 0029 decision 6 for the delivery code only).
                    text = (HANDOVER_NEW_RIDER.format(code=code) if milestone.get("rider_changed")
                            else text + HANDOVER_INLINE.format(code=code))
                    if milestone.get("rider_changed") and open_count > 1:
                        text = f"{order_number} · {text}"
                event_keys = ", ".join(item["event_key"] for item in claim["events"])
                history = f"Order event ({'collection' if milestone.get('collection') else 'delivery'}): {text}"
                if event_keys:
                    history += f" Recorded events: {event_keys}."
                if code:
                    history += f" {DELIVERY_CODE_FACT.format(order=order_number, code=code)}"
                if claim.get("thread_started"):
                    history = f"{_order_start(claim, receipt_text, pages.get(order_number), paid=paid_start)}. {history}"
                sender_adapter = ThreadedSender(self.wa, state, event=True, quote=quote_for(state, order_number),
                                                order_number=order_number, code_message=bool(code),
                                                required=(code, HANDOVER_INLINE.format(code=code).strip()) if code else None)
                context = RunContext(sender, thread_id, wa_client=sender_adapter,
                                     event={"order_number": order_number, "version": version,
                                            "milestone": milestone, "order_started": paid_start} if claim["update_due"] else None)
                if claim["update_due"]:
                    try:
                        instruction = ((" Greet once by name if known, acknowledge the payment and state the current status (not confirmed or"
                                        " accepted before the restaurant accepts); call update_customer once.")
                                       if paid_start else " Call update_customer once with this wording unchanged.")
                        if code:
                            instruction += " The update must include the delivery code exactly."
                        if paid_start and release:
                            instruction += f' Include this sentence verbatim: "{collection_contact(claim).strip()}"'
                        await runner.run(context, message=SystemMessage(content=history + instruction),
                                         state_update_dict=updates)
                    except Exception as exc:
                        logger.warning("ordelo_wa: event run failed error_type={}", type(exc).__name__)
                    if not sender_adapter.attempted:
                        fallback = text
                        if paid_start:
                            name = display_name(state.get("wa_name") or updates.get("wa_name"))
                            fallback = f"Hi{', ' + name if name else ''}! {text}"
                        try:
                            await sender_adapter.send_message(to=sender, text=fallback)
                        except Exception as exc:
                            logger.warning("ordelo_wa: event send refused or failed order={} error_type={}",
                                           order_number, type(exc).__name__)
                            return False
                        await runner.run(RunContext(sender, thread_id), persist_only=True,
                                         message=SystemMessage(content=f"Already sent to the customer: {fallback}"))
                    accepted = sender_adapter.returned
                    if sender_adapter.update_changed:
                        await runner.run(RunContext(sender, thread_id), persist_only=True,
                                         state_update_dict={"last_update_text": sender_adapter.last_update_text})
                    if sender_adapter.attempted and not accepted:
                        logger.warning("ordelo_wa: event send refused or failed order={}", order_number)
                else:
                    await runner.run(context, message=SystemMessage(content=history), persist_only=True,
                                     state_update_dict=updates)
                    accepted = True
                if (milestone.get("state") in {"delivered", "collected", "cancelled"}
                        and state.get("order_number") in (None, order_number)):
                    # Q12: release the current-order pair after the terminal update; another order's pair is kept.
                    await runner.run(RunContext(sender, thread_id), persist_only=True,
                                     state_update_dict={"order_number": None, "reply_to_msg_id": None,
                                                        "retain_thread": retain_orders(orders)})
                if release and claim["update_due"] and sender_adapter.returned:
                    # Fresh snapshot, as the event run may have written state; fall back to this ticket's record
                    # defensively so a missing entry cannot raise.
                    record = orders[order_number]
                    orders = dict((await runner.snapshot(thread_id)).get("linked_orders") or {})
                    base = orders.get(order_number) or record
                    orders[order_number] = {**base, "flags": {**base["flags"], "released": True}}
                    await runner.run(RunContext(sender, thread_id), persist_only=True,
                                     state_update_dict={"linked_orders": orders, "retain_thread": retain_orders(orders)})
                # SQL binds an event-ticket late claim to that ticket's dispatch and its once-only marker;
                # an already combined claim therefore cannot produce a second separate send.
                handover = not claim["update_due"] and milestone.get("state") in HANDOVER_STATES
        finally:
            await self.rpc("ordelo_wa_order_event_finish", p_ticket=ticket, p_accepted=accepted)
        return handover

    async def _instructions_seen(self, runner: Any, claim: dict, state: dict, sender: str, thread_id: str) -> bool:
        """Phase 4: the rider acknowledged this order's updated delivery instructions. Sends ONE fixed line (no LLM)
        quoting only this order's receipt, once per event_key (recorded in state, so a re-claim stays silent), and
        records history. Returns True when the line was sent. A send failure is not recorded, so a retry may resend."""
        from langchain_core.messages import SystemMessage
        from ordelo_wa_agent.graph import RunContext
        from ordelo_wa_agent.send import ThreadedSender

        order_number = claim["order_number"]
        done = list(state.get("instruction_acks") or [])
        keys = [item.get("event_key") for item in claim.get("events") or []
                if item.get("event_type") == INSTRUCTIONS_ACKNOWLEDGED
                or str(item.get("event_key") or "").startswith(INSTRUCTIONS_ACKNOWLEDGED + ":")]
        keys = [key or INSTRUCTIONS_ACKNOWLEDGED for key in keys]
        fresh = [key for key in keys if f"{order_number}:{key}" not in done]
        if not fresh:
            return False
        try:
            await ThreadedSender(self.wa, state, quote=quote_for(state, order_number)).send_message(
                to=sender, text=INSTRUCTIONS_SEEN)
        except Exception as exc:
            logger.warning("ordelo_wa: instruction acknowledgement send failed error_type={}", type(exc).__name__)
            return False
        done.extend(f"{order_number}:{key}" for key in fresh)
        await runner.run(RunContext(sender, thread_id), persist_only=True,
                         message=SystemMessage(content=f"Already sent to the customer: {INSTRUCTIONS_SEEN}"),
                         state_update_dict={"instruction_acks": done[-50:]})
        return True

    async def order_page_url(self, claim: dict) -> str | None:
        """The order-page URL on any claimed ticket once payment is complete (a state past awaiting_payment), so an
        invitation-bound chat also gets it; else None. The claim carries the frontend town slug as top-level `town`."""
        town = claim.get("town")
        if ((claim.get("milestone") or {}).get("state") in (None, "awaiting_payment")
                or not isinstance(town, str) or not TOWN_SLUG.fullmatch(town)):
            return None
        try:
            base = await self.storefront.base()
        except Exception as exc:
            logger.warning("ordelo_wa: order page unavailable error_type={}", type(exc).__name__)
            return None
        return order_page(base, town, claim["order_number"])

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
        claim = await self.rpc("ordelo_wa_handover_claim", p_ticket=ticket, p_dispatch_id=None)
        for delay in HANDOVER_RETRY_DELAYS:
            if not isinstance(claim, dict) or claim.get("result") != "deferred":
                break
            await asyncio.sleep(delay)
            claim = await self.rpc("ordelo_wa_handover_claim", p_ticket=ticket, p_dispatch_id=None)
        if isinstance(claim, dict) and claim.get("result") == "deferred":
            logger.warning("ordelo_wa: late handover deferred beyond retry window")
        elif claim and re.fullmatch(r"[0-9]{1,8}", str(claim.get("code") or "")):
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
            updates = {}
            message = None
            if claim.get("thread_started"):
                updates["welcomed"] = True
                orders = dict(state.get("linked_orders") or {})
                if "milestone" in claim and order not in orders:
                    orders[order] = order_record(order, claim["milestone"])
                    updates.update(linked_orders=orders, retain_thread=retain_orders(orders))
                message = SystemMessage(content=_order_start(claim))
            if kind == "handover_code":
                await self._late_code(runner, sender, thread_id, order, value, message, updates)
                return
            details = dict(state.get("private_details") or {})
            details[order] = {**details.get(order, {}), kind: value}
            updates["private_details"] = details
            await runner.run(
                RunContext(sender, thread_id, private_kind=kind, private_order=order), persist_only=True,
                message=message, state_update_dict=updates,
            )

    async def _late_code(self, runner: Any, sender: str, thread_id: str, order: str, code: str,
                         start: Any, updates: dict) -> None:
        """A delivery code released after the rider update (proof ticket): an agent event run, like an order event,
        with the fixed HANDOVER wording and DELIVERY_CODE_FACT in its history, so the agent can repeat the code later.
        No send attempted -> one fixed send, recorded. Runs under the caller's sender lock."""
        from langchain_core.messages import SystemMessage

        from ordelo_wa_agent.graph import RunContext
        from ordelo_wa_agent.send import ThreadedSender

        if start is not None or updates:
            await runner.run(RunContext(sender, thread_id), persist_only=True, message=start,
                             state_update_dict=updates)
        state = await runner.snapshot(thread_id)
        text = HANDOVER.format(order=order, code=code)
        adapter = ThreadedSender(self.wa, state, event=True, quote=quote_for(state, order), order_number=order,
                                 code_message=True, required=(code, text))
        history = f"Order event (delivery): {text} {DELIVERY_CODE_FACT.format(order=order, code=code)}"
        try:
            await runner.run(RunContext(sender, thread_id, wa_client=adapter, event={"order_number": order}),
                             message=SystemMessage(content=history + " Call update_customer once with this wording unchanged."))
        except Exception as exc:
            logger.warning("ordelo_wa: late code run failed error_type={}", type(exc).__name__)
        if not adapter.attempted:
            try:
                await adapter.send_message(to=sender, text=text)
            except Exception as exc:
                logger.warning("ordelo_wa: late code send refused or failed order={} error_type={}",
                               order, type(exc).__name__)
                return
            await runner.run(RunContext(sender, thread_id), persist_only=True,
                             message=SystemMessage(content=f"Already sent to the customer: {text}"))
        if adapter.update_changed:
            await runner.run(RunContext(sender, thread_id), persist_only=True,
                             state_update_dict={"last_update_text": adapter.last_update_text})
