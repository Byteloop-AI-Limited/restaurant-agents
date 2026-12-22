"""Customer-support escalation to Overwatch (phase 3): the logic behind the escalate_to_overwatch tool.
    . Depends on Progress.rpc only (service-role Supabase RPC, the path ordelo_wa_status uses); no HTTP here.
    . resend_receipt sends the customer's receipt itself (ordelo_wa_receipt_resend, defined in OrdeloAgent
      ordelo_datamodels/notifications/ordelo_wa_receipt.sql): one provider attempt, never repeated.
    . The RPC ordelo_wa_support_raise records or claims the case and, when an alert is due, asks OrdeloAgent to send
      the Telegram message; escalate never sends anything and never repeats a call.
  Functions/Classes
    . Category, CATEGORIES, RiderLocationOutcome, escalate, update_instructions, rider_location (phase 4:
      rider_instruction_save, defined in OrdeloAgent
      ordelo_datamodels/ordering/rider_instruction_update.sql), resend_receipt
  Key Functions:
    . escalate - resolve the order (linked to this chat only), call the RPC with the verified sender, map the result
      to {"result", "order_number", "category"} (plus raised_at HH:MM UK time for "recent"); any failure is "error"
"""

from datetime import datetime
from typing import Any, Literal, get_args
from zoneinfo import ZoneInfo

from loguru import logger

from ordelo_wa_agent.menu_card import send_url_card
from ordelo_wa_agent.progress import RECEIPT_BUTTON, print_hint, render_receipt
from ordelo_wa_agent.rider_location import deliver_pin, pin_name

Category = Literal[
    "human_request", "cancellation_request", "missing_delivery", "late_delivery", "wrong_or_missing_items",
    "food_quality", "address_change", "refund_request", "payment_issue", "restaurant_unreachable", "other",
]
CATEGORIES = frozenset(get_args(Category))
RESULTS = frozenset({"raised", "reminded", "recent", "unavailable", "no_access", "invalid"})
SUMMARY_MAX = 300


def _uk_time(value: Any) -> str | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/London")).strftime("%H:%M")
    except ValueError:
        return None


async def escalate(progress, sender: str, category: str, summary: str | None, order_number: str | None, *,
                   linked: set[str], selected: str | None, tracked: str | None) -> dict:
    """Order: a requested order must be linked to this chat (else no_access before any RPC); otherwise the selected
    order, the tracked order or none (a chat with no order may still need support)."""
    requested = order_number.strip().upper() if order_number and order_number.strip() else None
    if requested:
        order = requested if requested in linked else None
    else:
        order = selected if selected in linked else tracked
    reply = {"order_number": order, "category": category}
    if requested and order is None:
        return {"result": "no_access", **reply}
    if category not in CATEGORIES:
        return {"result": "invalid", **reply}
    text = " ".join(summary.split())[:SUMMARY_MAX].strip() if isinstance(summary, str) else ""
    try:
        data = await progress.rpc("ordelo_wa_support_raise", p_sender=sender, p_order_number=order,
                                  p_category=category, p_summary=text or None)
    except Exception as exc:
        logger.warning("ordelo_wa: support escalation failed error_type={}", type(exc).__name__)
        return {"result": "error", **reply}
    result = data.get("result") if isinstance(data, dict) else None
    if result not in RESULTS:
        return {"result": "error", **reply}
    if result == "recent" and (raised := _uk_time(data.get("raised_at"))):
        reply["raised_at"] = raised
    return {"result": result, **reply}


INSTRUCTION_RESULTS = frozenset({"saved", "unclear", "too_late", "not_delivery", "no_access", "invalid"})
INSTRUCTION_MAX = 300


async def update_instructions(progress, sender: str, text: str | None, order_number: str | None, *,
                              linked: set[str], selected: str | None, tracked: str | None) -> dict:
    """Phase 4: save delivery instructions through rider_instruction_save. A requested order must be linked to this
    chat (else no_access before any RPC); otherwise the selected, then the tracked order. Returns
    {"result", "rider_assigned"}; any failure is "error"."""
    requested = order_number.strip().upper() if order_number and order_number.strip() else None
    order = (requested if requested in linked else None) if requested else (selected if selected in linked else tracked)
    if order is None:
        return {"result": "no_access", "rider_assigned": False}
    clean = " ".join(text.split()) if isinstance(text, str) else ""
    if not clean:
        return {"result": "invalid", "rider_assigned": False}
    clean = clean[:INSTRUCTION_MAX].strip()
    try:
        data = await progress.rpc("rider_instruction_save", p_sender=sender, p_order_number=order, p_text=clean)
    except Exception as exc:
        logger.warning("ordelo_wa: delivery instructions save failed error_type={}", type(exc).__name__)
        return {"result": "error", "rider_assigned": False}
    result = data.get("result") if isinstance(data, dict) else None
    if result not in INSTRUCTION_RESULTS:
        return {"result": "error", "rider_assigned": False}
    out = {"result": result, "rider_assigned": result == "saved" and bool(data.get("rider_assigned"))}
    if result == "not_delivery":
        status = await _collection_status(progress, sender, order)
        if status:
            out["collection_status"] = status
    return out


async def _collection_status(progress, sender: str, order: str) -> str | None:
    """The order's own progress sentence, so a collection order answer never invents a state (live 12 Dec: the model
    said 'waiting for you to collect it' while the kitchen was still preparing). Best effort: None on any failure."""
    try:
        data = await progress.status(sender, order, now=datetime.now(ZoneInfo("UTC")))
        orders = data.get("orders") if isinstance(data, dict) else None
        reply = next((o.get("reply") for o in orders or [] if o.get("order_number") == order), None)
        return reply if isinstance(reply, str) and reply else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("ordelo_wa: collection status for instructions failed error_type={}", type(exc).__name__)
        return None


LOCATION_RESULTS = frozenset({
    "prompt", "waiting", "replay", "not_picked_up", "not_inflight", "no_access", "not_delivery", "invalid",
})


class RiderLocationOutcome(dict):
    """A model-safe location result with pin metadata kept off the tool JSON."""

    def __init__(self, public: dict, *, order: str | None = None, observed_at: str | None = None) -> None:
        super().__init__(public)
        self.order = order
        self.observed_at = observed_at


async def rider_location(progress, sender: str, message_id: str | None, order_number: str | None, *,
                         linked: set[str], selected: str | None, tracked: str | None, location_sender) -> dict:
    """Request a location for a linked order and deliver a fresh claimed pin in this already locked turn."""
    requested = order_number.strip().upper() if order_number and order_number.strip() else None
    order = (requested if requested in linked else None) if requested else (selected if selected in linked else tracked)
    if order is None:
        return {"result": "no_access"}
    try:
        data = await progress.rpc(
            "ordelo_wa_rider_location_request", p_sender=sender, p_order_number=order, p_message_id=message_id
        )
    except Exception as exc:
        logger.warning("ordelo_wa: rider location request failed error_type={}", type(exc).__name__)
        return {"result": "error"}
    result = data.get("result") if isinstance(data, dict) else None
    if result not in LOCATION_RESULTS | {"pin", "limit_reached"}:
        return {"result": "error"}
    if result not in {"pin", "limit_reached"} or not data.get("ticket"):
        return {"result": result}
    try:
        claim = await progress.rpc("ordelo_wa_rider_location_claim", p_ticket=data["ticket"])
    except Exception as exc:
        logger.warning("ordelo_wa: rider location claim failed error_type={}", type(exc).__name__)
        return {"result": result, "pin_sent": False} if result == "limit_reached" else {"result": "error"}
    if not isinstance(claim, dict) or claim.get("result") != "claimed":
        return {"result": result, "pin_sent": False} if result == "limit_reached" else {"result": "error"}
    claim["reply_to_message_id"] = getattr(location_sender, "default_quote", None)
    sent = await deliver_pin(claim, location_sender)
    await progress.rpc("ordelo_wa_rider_location_finish", p_ticket=data["ticket"], p_sent=sent)
    details = pin_name(claim)
    if not sent or not details:
        return {"result": "limit_reached", "pin_sent": False} if result == "limit_reached" else {"result": "error"}
    public = {"result": "limit_reached", "pin_sent": True, "taken_at": details[1]} if result == "limit_reached" else {
        "result": "pin_sent", "taken_at": details[1], "kind": details[2],
    }
    return RiderLocationOutcome(public, order=claim["order_number"], observed_at=str(claim["observed_at"]))


CARD_BODY_MAX = 1024  # WhatsApp's limit for a message with a button; a longer receipt goes out as plain text


async def resend_receipt(progress, storefront, sender: str, order_number: str | None, *,
                         default_order: str | None, wa) -> dict:
    """Send the receipt of a paid order again because the customer asked. SQL decides access from the verified sender,
    so an order finished in an earlier chat thread still works while its binding is live. Returns {"result": "sent",
    "order_number", "itemised"}, "choose" (with order_numbers), "not_charged", "no_access" or "error"."""
    order = order_number.strip().upper() if order_number and order_number.strip() else default_order
    try:
        data = await progress.rpc("ordelo_wa_receipt_resend", p_sender=sender, p_order_number=order)
    except Exception as exc:
        logger.warning("ordelo_wa: receipt resend lookup failed error_type={}", type(exc).__name__)
        return {"result": "error"}
    result = data.get("result") if isinstance(data, dict) else None
    if result == "choose":
        return {"result": "choose", "order_numbers": data.get("order_numbers") or []}
    if result in {"not_charged", "no_access"}:
        return {"result": result, **({"order_number": order} if order else {})}
    if result != "ok":
        return {"result": "error"}
    number = data["order_number"]
    text = render_receipt(data)
    card = text
    try:
        url = await progress.order_page_url(
            {"order_number": number, "town": data.get("town"), "milestone": {"state": data.get("state")}})
        if url:  # the order finder has no print button, so the hint goes only with the order page
            url = f"{url}#receipt"
            card = f"{text}\n\n{print_hint(data, button=True)}"
            text = f"{text}\n\n{print_hint(data, button=False)}"
        else:
            url = await storefront.order_finder()
    except Exception as exc:
        logger.warning("ordelo_wa: receipt page unavailable error_type={}", type(exc).__name__)
        url = None
    try:
        if url and len(card) <= CARD_BODY_MAX:
            await send_url_card(wa, to=sender, url=url, body=card, title=RECEIPT_BUTTON)
        else:
            await wa.send_message(to=sender, text=f"{text}\n{url}" if url else text, reply_to_message_id=None)
    except Exception as exc:
        # The provider may have accepted it, so it is not sent again in this turn.
        logger.warning("ordelo_wa: receipt resend failed error_type={}", type(exc).__name__)
        return {"result": "error"}
    return {"result": "sent", "order_number": number, "itemised": data.get("kind") == "full"}
