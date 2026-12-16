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
    ({"state": "waiting_for_restaurant"}, "Waiting for the restaurant to accept your order."),
    ({"state": "waiting_for_restaurant", "collection": True}, "Waiting for the restaurant to accept your order."),
    ({"state": "accepted"}, "The restaurant has accepted your order. We're assigning a rider and will keep you updated."),
    ({"state": "accepted", "collection": True}, "The restaurant is preparing your food."),
    ({"state": "preparing", "pickup": "18:40"}, "The restaurant is preparing your food. The rider will collect it from the restaurant at 18:40 UK time."),
    ({"state": "preparing", "pickup": "18:40", "collection": True}, "Your order will be ready to collect at 18:40 UK time."),
    ({"state": "looking_for_rider", "pickup": "18:40"},
     "The restaurant has accepted your order. We're assigning a rider and will keep you updated."),
    ({"state": "looking_for_rider", "rider_changed": True}, "The restaurant has accepted your order. We're assigning a rider and will keep you updated."),
    ({"state": "rider_assigned", "rider": 1514, "pickup": "18:40"},
     "A rider has been assigned and the restaurant is preparing your food. The rider will collect it from the restaurant at 18:40 UK time."),
    ({"state": "rider_assigned", "rider": 1516, "rider_changed": True}, "A new rider has been assigned."),
    ({"state": "on_its_way", "pickup": "18:40"}, "Your rider has picked up your order and will be with you shortly."),
    ({"state": "ready_for_collection", "collection": True}, "Your order is ready to collect."),
    ({"state": "delivered", "pickup": "18:40"}, "Your order was delivered."),
    ({"state": "collected", "collection": True}, "Your order was collected."),
    ({"state": "preparing", "pickup": "29:10"}, "The restaurant is preparing your food."),
    ({"state": "preparing", "pickup": "18:40", "collection": None}, "The restaurant is preparing your food."),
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
    reply = "A rider has been assigned and the restaurant is preparing your food. The rider will collect it from the restaurant at 00:05 UK time tomorrow."
    assert result == {"orders": [{
        "order_number": ORDER,
        "progress": f"{ORDER} · {reply}", "reply": reply,
        "state": "rider_assigned", "mode": "delivery",
        "timing": {
            "placed_at": "23:40 UK time", "pickup_at": "00:05 UK time tomorrow",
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
    reply = "Your order will be ready to collect at 00:05 UK time."
    status = f"{ORDER} · {reply}"
    assert await service.status(SENDER, ORDER) == {
        "orders": [{"order_number": ORDER, "progress": status, "details": "2 × Chips"}],
    }
    assert await service.status(SENDER, ORDER, now=NOW) == {"orders": [{
        "order_number": ORDER, "progress": status, "reply": reply, "state": "preparing", "mode": "collection",
        "timing": {},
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
    assert order["progress"] == f"{ORDER} · The restaurant is preparing your food."
    assert "pickup_at" not in order["timing"]


def _event_service(milestone, *, town="orpington", base="https://ordelo.example.test/", state=None):
    @asynccontextmanager
    async def locked(sender):
        assert sender == SENDER
        yield

    wa = SimpleNamespace(send_message=AsyncMock(), send_image=AsyncMock())
    storefront = SimpleNamespace(base=AsyncMock(return_value=base))
    service = Progress(None, wa, storefront)
    claim = {
        "result": "claimed", "chat_thread_id": THREAD, "destination": SENDER, "version": 2,
        "order_number": ORDER, "subscription_id": "subscription", "update_due": True,
        "milestone": milestone, "events": [], "town": town,
        "restaurant_name": "Burger Nation", "restaurant_phone": "01689 123456",
    }
    service.rpc = AsyncMock(side_effect=[claim, {"result": "not_paid"}, None])
    checkpoint = dict(state or {})

    async def run(*args, **kwargs):
        checkpoint.update(kwargs.get("state_update_dict") or {})

    runner = SimpleNamespace(locked=locked, snapshot=AsyncMock(side_effect=lambda _: dict(checkpoint)),
                             run=AsyncMock(side_effect=run))
    return service, wa, runner


async def test_due_event_records_order_page_and_sends_plain_fallback():
    service, wa, runner = _event_service({"state": "preparing", "collection": True, "pickup": "18:40"})
    await service.order_event("ticket", runner)
    url = f"https://ordelo.example.test/town/orpington/orders/{ORDER}"
    assert runner.run.await_args_list[0].kwargs["state_update_dict"]["order_pages"] == {ORDER: url}
    assert wa.send_message.await_args.kwargs["text"] == (
        "Your order will be ready to collect at 18:40 UK time. "
        "For any further updates, please call Burger Nation on 01689 123456."
    )
    service.rpc.assert_awaited_with("ordelo_wa_order_event_finish", p_ticket="ticket", p_accepted=True)


@pytest.mark.parametrize("milestone, town", [
    ({"state": "preparing"}, None), ({"state": "preparing"}, "../evil"),
    ({"state": "awaiting_payment"}, "orpington"),
])
async def test_due_event_without_order_page_sends_plain_fallback(milestone, town):
    service, wa, runner = _event_service(milestone, town=town)
    await service.order_event("ticket", runner)
    assert "order_pages" not in runner.run.await_args_list[0].kwargs["state_update_dict"]
    assert "buttons" not in wa.send_message.await_args.kwargs
    if town is None:
        service.storefront.base.assert_not_awaited()


async def test_a_known_order_page_is_kept():
    known = {ORDER: "https://ordelo.example.test/town/orpington/orders/" + ORDER}
    service, wa, runner = _event_service({"state": "accepted"}, town="salisbury", state={"order_pages": known})
    await service.order_event("ticket", runner)
    assert "order_pages" not in runner.run.await_args_list[0].kwargs["state_update_dict"]
    assert "buttons" not in wa.send_message.await_args.kwargs
