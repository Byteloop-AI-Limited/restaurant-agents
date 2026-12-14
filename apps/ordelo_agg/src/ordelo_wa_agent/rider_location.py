"""Rider-location pin delivery primitives for claimed Ordelo WhatsApp tickets.
  . Uses the claim values returned by ordelo_wa_rider_location_claim and sends exactly one provider attempt.
  . Converts observation timestamps to Europe/London for the WhatsApp pin label and thread note.
  Functions/Classes
    . pin_time, pin_name, pin_note, deliver_pin
  Key Functions:
    . deliver_pin - send the pin with the claim's explicit receipt quote and report only provider success
"""

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ordelo_wa_agent.send import ThreadedSender


def pin_time(observed_at: Any) -> str | None:
    """Return the observation's Europe/London wall time, or None for an invalid RPC response."""
    try:
        return datetime.fromisoformat(str(observed_at).replace("Z", "+00:00")).astimezone(
            ZoneInfo("Europe/London")
        ).strftime("%H:%M")
    except ValueError:
        return None


def pin_name(claim: dict) -> tuple[str, str, str] | None:
    """Return (name, time, kind) for a claim whose source and observation timestamp are recognised."""
    taken_at = pin_time(claim.get("observed_at"))
    source = claim.get("source")
    if not taken_at or source not in {"telegram_current", "whatsapp_current", "restaurant_confirmation"}:
        return None
    if source == "restaurant_confirmation":
        return f"Collected from the restaurant at {taken_at}", taken_at, "pickup"
    return f"Rider's location at {taken_at}", taken_at, "rider"


def pin_note(taken_at: str) -> str:
    """The exact non-model history record for a successfully shared one-time pin."""
    return f"[Shared the rider's location pin, taken at {taken_at} UK time]"


async def deliver_pin(claim: dict, sender: ThreadedSender) -> bool:
    """Send exactly one claimed pin. Any provider exception is an ambiguous failed send and is never retried."""
    details = pin_name(claim)
    if not details:
        return False
    name, _, _ = details
    try:
        await sender.send_location(
            to=claim["destination"],
            latitude=claim["latitude"],
            longitude=claim["longitude"],
            name=name,
            address=None,
            reply_to_message_id=claim.get("reply_to_message_id"),
        )
    except Exception:
        return False
    return True
