"""Rendering of the existing public milestone text."""

import pytest

from ordelo_wa_agent.progress import render


@pytest.mark.parametrize("state,expected", [
    ({"state": "waiting_for_restaurant"}, "Payment authorised. We’re waiting for the restaurant to accept your order."),
    ({"state": "accepted"}, "The restaurant has accepted your order."),
    ({"state": "looking_for_rider", "pickup": "18:40"},
     "The restaurant is preparing your order. We’re finding a rider. Restaurant pickup estimate: 18:40 UK time."),
    ({"state": "looking_for_rider", "rider_changed": True}, "Your rider couldn’t continue, so we’re finding another rider."),
    ({"state": "rider_assigned", "rider": 1514}, "A rider has been assigned."),
    ({"state": "rider_assigned", "rider": 1516, "rider_changed": True}, "A new rider has been assigned."),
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

    assert render({"order_number": "STRK-TEST-11", "collection": False, **state}) == f"STRK-TEST-11 · {expected}"
