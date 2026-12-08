"""Public milestone rendering, scoped timing, and outgoing progress callbacks."""

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ordelo_wa_agent.progress import NO_ACCESS, Progress, render


ORDER = "STRK-TEST-11"
SENDER = "447700900001"
THREAD = "ORDELO_WA-00000000-0000-0000-0000-000000000001"
NOW = datetime(2026, 12, 7, 23, 55, tzinfo=UTC)


@pytest.mark.parametrize("state,expected", [
    ({"state": "waiting_for_restaurant"}, "Payment authorised. We’re waiting for the restaurant to accept your order."),
    ({"state": "accepted"}, "The restaurant has accepted your order."),
    ({"state": "looking_for_rider", "pickup": "18:40"},
     "The restaurant is preparing your order. We’re finding a rider. Restaurant pickup estimate: 18:40 UK time."),
    ({"state": "looking_for_rider", "rider_changed": True}, "Your rider couldn’t continue, so we’re finding another rider."),
    ({"state": "rider_assigned", "rider": 1514}, "A rider has been assigned."),
    ({"state": "rider_assigned", "rider": 1516, "rider_changed": True}, "A new rider has been assigned."),
    ({"state": "on_its_way", "pickup": "18:40"}, "Your order is on its way."),
    ({"state": "delivered", "pickup": "18:40"}, "Your order was delivered."),
    ({"state": "preparing", "pickup": "29:10"}, "The restaurant is preparing your order."),
    ({"state": "preparing", "pickup": "18:40", "collection": None}, "The restaurant is preparing your order."),
    ({"state": "cancelled", "reason": "no_rider", "payment": "release_pending"},
     "Your order was cancelled because no rider was available. We’re releasing your payment hold."),
    ({"state": "cancelled", "reason": "not_answered", "payment": "released"},
     "The restaurant didn’t confirm your order in time, so it was cancelled. Your payment hold has been released."),
    ({"state": "cancelled", "reason": "restaurant_declined", "payment": "refund_pending"},
     "The restaurant couldn’t accept your order, so it was cancelled. We’re arranging your refund."),
    ({"state": "cancelled", "reason": "no_rider", "payment": "refunded"},
     "Your order was cancelled because no rider was available. Your payment has been refunded."),
    ({"state": "cancelled", "reason": "other", "payment": "bogus"}, "Your order was cancelled."),
    ({"state": "something_new"}, "Your order has an update. Check your order page for details."),
])
def test_render_milestones(state, expected):
    assert render({"order_number": ORDER, "collection": False, **state}) == f"{ORDER} · {expected}"


async def test_status_projects_dated_timing_and_no_private_fields():
    service = Progress(None, None, None)
    service.rpc = AsyncMock(return_value=[{
        "order_number": ORDER, "state": "rider_assigned", "collection": False, "pickup": "00:05",
        "timing": {
            "placed_at": "2026-12-07T23:40:00Z", "pickup_at": "2026-12-08T00:05:00Z",
            "customer_secret": "sentinel_timing_secret", "arrival_eta_minutes": 5,
        },
        "details": {"items": [{"name": "sentinel_unlocked_summary"}]},
        "private_link": "sentinel_link", "code": "sentinel_code", "destination": "sentinel_phone",
        "address": "sentinel_address", "rider": "sentinel_dispatch", "payment_secret": "sentinel_payment",
    }])
    result = await service.status(SENDER, ORDER, now=NOW)
    service.rpc.assert_awaited_once_with("ordelo_wa_status", p_sender=SENDER, p_order_number=ORDER)
    assert "sentinel" not in json.dumps(result)
    assert result == {"orders": [{
        "order_number": ORDER,
        "progress": f"{ORDER} · A rider has been assigned. Restaurant pickup estimate: 2026-12-08 00:05 GMT.",
        "state": "rider_assigned", "mode": "delivery",
        "timing": {
            "placed_at": "2026-12-07 23:40 GMT", "pickup_at": "2026-12-08 00:05 GMT",
            "elapsed_since_placement_minutes": 15, "minutes_until_restaurant_pickup": 10,
            "pickup_estimate_kind": "restaurant_pickup", "pickup_estimate_status": "upcoming",
            "arrival_eta_available": False,
        },
    }]}


async def test_scoped_status_miss_does_not_fall_back_to_another_order():
    service = Progress(None, None, None)
    service.rpc = AsyncMock(return_value=[])
    assert await service.status(SENDER, ORDER, now=NOW) == {"message": NO_ACCESS}
    service.rpc.assert_awaited_once_with("ordelo_wa_status", p_sender=SENDER, p_order_number=ORDER)


async def test_legacy_status_preserves_summary_and_does_not_infer_pickup_date():
    service = Progress(None, None, None)
    service.rpc = AsyncMock(return_value=[{
        "order_number": ORDER, "state": "preparing", "collection": True, "pickup": "00:05",
        "details": {"items": [{"name": "Chips", "quantity": 2}]},
    }])
    status = f"{ORDER} · The restaurant is preparing your order. Collection estimate: 00:05 UK time."
    assert await service.status(SENDER, ORDER) == {
        "orders": [{"order_number": ORDER, "progress": status, "details": "2 × Chips"}],
    }
    assert await service.status(SENDER, ORDER, now=NOW) == {"orders": [{
        "order_number": ORDER, "progress": status, "state": "preparing", "mode": "collection", "timing": {},
    }]}


async def test_multiple_authorized_orders_are_returned_without_autoselection():
    service = Progress(None, None, None)
    other_order = "STRK-TEST-12"
    service.rpc = AsyncMock(return_value=[
        {"order_number": ORDER, "state": "delivered", "collection": False},
        {"order_number": other_order, "state": "collected", "collection": True},
    ])
    result = await service.status(SENDER, None, now=NOW)
    service.rpc.assert_awaited_once_with("ordelo_wa_status", p_sender=SENDER, p_order_number=None)
    assert [(order["order_number"], order["mode"], order["timing"]) for order in result["orders"]] == [
        (ORDER, "delivery", {}), (other_order, "collection", {}),
    ]


async def test_invalid_absolute_pickup_does_not_fall_back_to_the_same_invalid_estimate():
    service = Progress(None, None, None)
    service.rpc = AsyncMock(return_value=[{
        "order_number": ORDER, "state": "preparing", "collection": True, "pickup": "23:20",
        "timing": {"placed_at": "2026-12-07T23:40:00Z", "pickup_at": "2026-12-07T23:20:00Z"},
    }])
    order, = (await service.status(SENDER, ORDER, now=NOW))["orders"]
    assert order["progress"] == f"{ORDER} · The restaurant is preparing your order."
    assert "pickup_at" not in order["timing"]


async def test_progress_check_status_button_is_bound_to_the_claimed_order():
    @asynccontextmanager
    async def locked(sender):
        assert sender == SENDER
        yield

    wa = SimpleNamespace(send_message=AsyncMock())
    service = Progress(None, wa, None)
    service.rpc = AsyncMock(side_effect=[{
        "result": "claimed", "chat_thread_id": THREAD, "destination": SENDER, "version": 2,
        "order_number": ORDER, "subscription_id": "subscription", "update_due": True,
        "milestone": {"state": "preparing", "collection": True}, "events": [],
    }, None])
    runner = SimpleNamespace(locked=locked, snapshot=AsyncMock(return_value={}), run=AsyncMock())
    await service.order_event("ticket", runner)
    args = wa.send_message.await_args.kwargs
    assert args["to"] == SENDER and args["text"].startswith(ORDER)
    check, stop = args["buttons"]
    assert check.title == "Check status"
    assert json.loads(check.callback_data) == {"action": "/OrdeloCheckStatus", "order_number": ORDER}
    assert stop.title == "Stop updates"
    assert json.loads(stop.callback_data) == {"action": "/OrdeloOption", "label": "Stop updates"}
    assert runner.run.await_args.kwargs["persist_only"] is True
    service.rpc.assert_awaited_with("ordelo_wa_order_event_finish", p_ticket="ticket", p_accepted=True)
