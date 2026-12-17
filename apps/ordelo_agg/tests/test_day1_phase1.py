"""Contract-independent day-one progress safeguards."""

from unittest.mock import AsyncMock

import pytest

from ordelo_wa_agent.graph import freeze_milestone
from ordelo_wa_agent.progress import HANDOVER_INLINE, HANDOVER_NEW_RIDER, label
from ordelo_wa_agent.send import ThreadedSender
from test_order_event_run import ORDER, chat, fire, finished, state


@pytest.mark.parametrize("old,new,expected", [
    ({"state": "accepted"}, {"state": "delivered"}, {"state": "delivered"}),
    ({"state": "delivered"}, {"state": "accepted"}, {"state": "delivered"}),
    ({"state": "collected"}, {"state": "cancelled"}, {"state": "collected"}),
    ({"state": "cancelled", "reason": "no_rider", "payment": "release_pending"},
     {"state": "accepted", "payment": "released"},
     {"state": "cancelled", "reason": "no_rider", "payment": "released"}),
    ({"state": "cancelled", "payment": "released"}, {"payment": "refunded"},
     {"state": "cancelled", "payment": "refunded"}),
    ({"state": "cancelled", "payment": "refunded"}, {"payment": "released"},
     {"state": "cancelled", "payment": "refunded"}),
    ({"state": "delivered", "payment": "released"}, {"payment": "refunded"},
     {"state": "delivered", "payment": "released"}),
])
def test_freeze(old, new, expected):
    assert freeze_milestone(old, new) == expected


def test_payment_only_and_wording():
    old = {"state": "cancelled", "reason": "no_rider", "payment": "release_pending"}
    new = {**old, "payment": "released"}
    assert label(new, previous=old) == "Your payment hold has been released."
    assert label({**new, "reason": "not_answered"}, previous=old).startswith("The restaurant")
    assert HANDOVER_INLINE == " Your delivery code is {code}: give it to the rider when your order arrives. Ordelo will never ask you for it."
    assert HANDOVER_NEW_RIDER == "A new rider has been assigned. Your delivery code is still {code}: give it to the rider when your order arrives."


async def test_sender_suppression_failure_and_code_bypass():
    client = AsyncMock()
    state = {"last_update_text": {ORDER: "same"}}
    sender = ThreadedSender(client, state, event=True, order_number=ORDER)
    await sender.send_message(to="recipient", text="same")
    assert sender.attempted and sender.returned
    client.send_message.assert_not_awaited()
    client.send_message.side_effect = RuntimeError("failure")
    with pytest.raises(RuntimeError):
        await sender.send_message(to="recipient", text="different")
    assert sender.last_update_text == {ORDER: "same"} and not sender.update_changed
    client.send_message.side_effect = None
    secret = "fake-private-value"
    code_sender = ThreadedSender(client, state, event=True, order_number=ORDER, code_message=True)
    await code_sender.send_message(to="recipient", text=secret)
    assert code_sender.last_update_text == {} and code_sender.update_changed
    assert secret not in str(code_sender.last_update_text)


async def test_event_duplicate_is_accepted_and_checkpointed():
    c = await chat()
    first = await fire(c, 1, name="accepted")
    second = await fire(c, 2, name="looking_for_rider")
    assert finished(c, first) == finished(c, second) == [True]
    assert len(c.wa.sent) == 1
    snapshot = await state(c.app)
    assert snapshot["linked_orders"][ORDER]["version"] == 2
    assert snapshot["last_update_text"][ORDER] == c.wa.sent[0]["text"]


async def test_final_receipt_has_no_track_button():
    c = await chat(paid=True)
    await fire(c, 1, name="cancelled")
    assert "Payment received" in c.wa.sent[0]["text"]
    assert "url" not in c.wa.sent[0] and "button" not in c.wa.sent[0]
