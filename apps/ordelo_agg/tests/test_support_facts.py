"""Support facts: pickup timing, payment wording, contacts, and rider-location freshness.
  Functions/Classes
    . row
  Key Functions:
    . test_rider_location_prompt_and_fresh_pin_fact - keeps the location rule and pin fact in the model context
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from ordelo_wa_agent.graph import PROMPT
from ordelo_wa_agent.progress import Progress, restaurant_contact
from ordelo_wa_agent.timing import order_timing


SENDER = "447700900123"


def row(picked, **extra):
    timing = {"placed_at": "2026-06-01T10:00:00Z", **({"rider_picked_up_at": picked} if picked else {})}
    return {"order_number": "SFCS-ABCD-12", "state": "on_its_way", "collection": False, "timing": timing, **extra}


async def status(r, now):
    service = Progress(None, None, None)
    service.rpc = AsyncMock(return_value=[r])
    return (await service.status(SENDER, None, now=now))["orders"][0]


PICK = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def test_rider_location_prompt_and_fresh_pin_fact():
    for needle in ["share_rider_location", "EVERY question about where the rider or food is right now",
                   'Never say "tracking" or "live"', "We've already asked your rider twice", "last_rider_pin_at"]:
        assert needle in PROMPT, needle


@pytest.mark.parametrize(("delta", "minutes", "long"), [
    (timedelta(minutes=29, seconds=59), 29, False),
    (timedelta(minutes=30), 30, True),
    (timedelta(minutes=45, seconds=1), 45, True),
])
async def test_thirty_minute_boundary(delta, minutes, long):
    order = await status(row("2026-06-01T12:00:00Z"), PICK + delta)
    assert order["timing"]["minutes_since_pickup"] == minutes
    assert order["timing"].get("long_since_pickup", False) is long
    assert order["timing"]["rider_picked_up_at"] == "13:00 UK time"  # BST wall time
    assert "rider_pickup" not in order


async def test_missing_pickup_event_is_unknown():
    order = await status(row(None), PICK)
    assert order["rider_pickup"] == "unknown"
    assert "minutes_since_pickup" not in order["timing"]
    assert "long_since_pickup" not in order["timing"]


async def test_collection_and_future_or_invalid_pickup_expose_nothing():
    collection = await status(row("2026-06-01T12:00:00Z", collection=True), PICK + timedelta(hours=1))
    assert "rider_picked_up_at" not in collection["timing"] and "rider_pickup" not in collection
    for bad in ("2026-06-01T13:00:00Z", "garbage", "2026-06-01T09:00:00Z"):  # future, invalid, before placement
        order = await status(row(bad), PICK)
        assert order["rider_pickup"] == "unknown"


async def test_delivered_never_flags_long_since_pickup():
    order = await status({**row("2026-06-01T12:00:00Z"), "state": "delivered"}, PICK + timedelta(hours=2))
    assert "long_since_pickup" not in order["timing"]


def test_dst_london_wall_time():
    spring = row("2026-03-29T00:59:00Z", timing={"placed_at": "2026-03-28T20:00:00Z",
                                                  "rider_picked_up_at": "2026-03-29T00:59:00Z"})
    assert order_timing(spring, datetime(2026, 3, 29, 1, 30, tzinfo=UTC))["rider_picked_up_at"] == "00:59 UK time"
    after = order_timing(spring, datetime(2026, 3, 29, 1, 30, tzinfo=UTC) + timedelta(hours=0))
    assert after["minutes_since_pickup"] == 31 and after["long_since_pickup"] is True
    spring["timing"]["rider_picked_up_at"] = "2026-03-29T01:00:00Z"  # 02:00 BST, first instant after the gap
    assert order_timing(spring, datetime(2026, 3, 29, 1, 30, tzinfo=UTC))["rider_picked_up_at"] == "02:00 UK time"
    autumn = {"order_number": "SFCS-A-1", "state": "on_its_way", "collection": False,
              "timing": {"placed_at": "2026-10-24T20:00:00Z", "rider_picked_up_at": "2026-10-25T00:30:00Z"}}
    assert order_timing(autumn, datetime(2026, 10, 25, 1, 5, tzinfo=UTC))["rider_picked_up_at"] == "01:30 UK time"
    autumn["timing"]["rider_picked_up_at"] = "2026-10-25T01:30:00Z"  # repeated hour, second pass = GMT 01:30
    facts = order_timing(autumn, datetime(2026, 10, 25, 2, 0, tzinfo=UTC))
    assert facts["rider_picked_up_at"] == "01:30 UK time" and facts["minutes_since_pickup"] == 30


@pytest.mark.parametrize(("state", "words"), [
    ("authorised", "A hold is placed on your card; you are charged when the order is picked up or collected."),
    ("captured", "Your payment has been taken."),
    ("release_pending", "We’re releasing your payment hold."),
    ("released", "Your payment hold has been released."),
    ("refund_pending", "We’re arranging your refund."),
    ("refunded", "Your payment has been refunded."),
])
async def test_payment_wording(state, words):
    order = await status(row(None, payment_state=state, state="preparing"), PICK)
    assert order["payment"] == {"state": state, "wording": words}


async def test_payment_absent_or_unknown_and_assignment_never_implies_capture():
    for extra in ({}, {"payment_state": None}, {"payment_state": "mystery"}):
        assert "payment" not in await status({**row(None), "state": "rider_assigned", **extra}, PICK)
    assert "captured" not in (await status({**row(None, payment_state="authorised"), "state": "rider_assigned"},
                                           PICK))["payment"]["wording"]


def test_contact_precedence_unlocked_details_then_public_phone():
    unlocked = {"restaurant": "Sfcs", "phone": "01234 567890"}
    assert restaurant_contact(unlocked, "01722433714") == {"restaurant": "Sfcs", "phone": "01234 567890"}
    assert restaurant_contact({"phone": "bad"}, "01722433714")["phone"] == "01722433714"
    assert restaurant_contact(None, "01689637476")["phone"] == "01689637476"
    assert restaurant_contact(None, None) is None
    assert restaurant_contact(None, "not a number") is None


async def test_status_contact_from_restaurant_phone_and_absent_without_it():
    assert (await status({**row(None), "restaurant_phone": "01722433714"}, PICK))["restaurant_contact"]["phone"] == "01722433714"
    assert "restaurant_contact" not in await status(row(None), PICK)


def test_prompt_rules():
    assert "approximate pickup time" in PROMPT and "long_since_pickup" in PROMPT
    assert "Never say captured because a rider is assigned" in PROMPT
    assert "escalate it as\nlate_delivery" in PROMPT


def test_payment_wording_covers_sql_vocabulary_and_handover():
    from ordelo_wa_agent.progress import PAYMENT_STATE_WORDS, payment_wording
    sql_states = {"pending", "authorised", "captured", "not_completed", "release_pending", "refund_pending",
                  "released", "refunded"}  # order_progress.sql header
    assert sql_states <= set(PAYMENT_STATE_WORDS)
    assert "picked up" in payment_wording("authorised", "preparing")
    assert "picked up" not in payment_wording("authorised", "on_its_way")
    assert "picked up" not in payment_wording("authorised", "delivered")
    assert "picked up" not in payment_wording("authorised", "collected")


def test_prompt_takes_pickup_time_only_from_latest_order_status():
    flat = " ".join(PROMPT.split())
    assert "taken only from timing.rider_picked_up_at in the latest order_status result" in flat


async def test_customer_turn_with_an_open_order_gets_fresh_facts_without_calling_order_status():
    """Live 12 Dec: the model answered an old scheduled pickup time from chat history instead of calling order_status."""
    import json as _json
    from langchain_core.messages import SystemMessage
    from test_app import FakeModel, PHONE, build, call, deliver
    from test_conversation import ClaimDb, ORDER
    db = ClaimDb()
    db.status = [{"order_number": ORDER, "state": "on_its_way", "collection": False,
                  "timing": {"placed_at": "2026-12-08T00:00:00Z", "rider_picked_up_at": "2026-12-08T00:01:00Z"}}]
    model = FakeModel(call("send_welcome_message"), call("send_options", text="Picked up at about 00:01."))
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "Hi")
    from ordelo_wa_agent.graph import RunContext, order_record
    from test_app import runner
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    await graph.run(RunContext(PHONE, thread), persist_only=True, state_update_dict={
        "retain_thread": True, "linked_orders": {ORDER: order_record(ORDER, {"state": "on_its_way", "collection": False})}})
    await deliver(app, wa, "when was it picked up?", mid="wamid.2")
    system = next(m for m in model.inputs[-1] if isinstance(m, SystemMessage)).content
    assert "Fresh order facts for this turn" in system and "rider_picked_up_at" in system
    assert _json.dumps(ORDER)[1:-1] in system
    # Live 14 Dec: the model copied earlier "too late" replies instead of calling the tool; the reminder sits AFTER the
    # history (the last model input), where it outweighs them.
    from ordelo_wa_agent.graph import FRESH_TURN_REMINDER
    last = model.inputs[-1][-1]
    assert isinstance(last, SystemMessage) and last.content == FRESH_TURN_REMINDER


async def test_turn_without_an_open_order_gets_no_reminder():
    from langchain_core.messages import SystemMessage
    from test_app import FakeModel, build, call, deliver
    from ordelo_wa_agent.graph import FRESH_TURN_REMINDER
    model = FakeModel(call("send_welcome_message"))
    app, wa = build(model=model)
    await deliver(app, wa, "Hi")
    assert not any(isinstance(m, SystemMessage) and m.content == FRESH_TURN_REMINDER for m in model.inputs[-1])
