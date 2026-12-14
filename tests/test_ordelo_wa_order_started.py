"""Offline order-event contract: unpaid drafts and paid order-started chats."""

import sys
from pathlib import Path

import pytest

# Reuse the peer application's offline graph, RPC and WhatsApp fakes.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/ordelo_agg/tests"))
from test_app import PHONE, call, deliver  # noqa: E402
from test_conversation import ORDER, event  # noqa: E402
from test_order_event_run import PAGE, RECEIPT, chat, finished  # noqa: E402

from ordelo_wa_agent.graph import RunContext, in_progress, retain_orders


@pytest.fixture(autouse=True)
def no_settle(monkeypatch):
    monkeypatch.setattr("ordelo_wa_agent.progress.EVENT_SETTLE", 0)


async def test_unpaid_active_thread_is_stored_but_not_open():
    c = await chat()
    ticket = event(c.db, c.thread, 1, name="awaiting_payment")
    await c.graph.services.progress.order_event(ticket, c.graph)
    snapshot = await c.graph.snapshot(c.thread)
    assert snapshot["linked_orders"][ORDER]["flags"]["open"] is False
    assert snapshot["retain_thread"] is False and not in_progress(snapshot)
    assert c.wa.sent == [] and c.model.inputs == [] and finished(c, ticket) == [True]
    # Old checkpoints may still carry the old open flag and retention value.
    snapshot["linked_orders"][ORDER]["flags"]["open"] = True
    snapshot["retain_thread"] = True
    assert not retain_orders(snapshot["linked_orders"]) and not in_progress(snapshot)


async def test_unpaid_order_does_not_block_menu():
    c = await chat(call("send_menu_link"))
    ticket = event(c.db, c.thread, 1, name="awaiting_payment")
    await c.graph.services.progress.order_event(ticket, c.graph)
    await deliver(c.app, c.wa, "Open menu", mid="menu")
    assert [button.title for button in c.wa.sent[-1]["buttons"]] == ["Share location", "Browse towns"]


async def test_no_chat_is_already_settled_without_run_send_or_finish():
    c = await chat()
    c.db.claims["ticket"] = {"result": "no_chat"}
    await c.graph.services.progress.order_event("ticket", c.graph)
    assert not c.model.inputs and not c.wa.sent and not c.db.finished


@pytest.mark.parametrize(("previous", "checkout", "expected"), [
    ("  Priya  Shah ", "Checkout Name", "Priya Shah"),
    (None, " Checkout Name ", "Checkout Name"),
    (None, None, None),
    ("bad 123456", "Checkout Name", "Checkout Name"),
])
async def test_paid_start_uses_receipt_and_safe_name(previous, checkout, expected):
    c = await chat(call("update_customer", message="Hi! Your order is confirmed."), paid=True)
    await c.graph.run(RunContext(PHONE, c.thread), persist_only=True, state_update_dict={"wa_name": previous})
    old = c.thread
    await c.graph.threads.close(old)
    c.thread = (await c.graph.threads.allocate(PHONE, touch=True))["thread_id"]
    ticket = event(c.db, c.thread, 1, name="waiting_for_restaurant", started=True, update_due=True)
    c.db.claims[ticket].update(previous_thread_id=old, customer_name=checkout, town="orpington")
    # A phone on the receipt RPC payload is not among the authorised rendered fields.
    original = dict(RECEIPT)
    RECEIPT["phone"] = "020 9999 8888"
    try:
        await c.graph.services.progress.order_event(ticket, c.graph)
    finally:
        RECEIPT.clear()
        RECEIPT.update(original)
    snapshot = await c.graph.snapshot(c.thread)
    assert snapshot.get("wa_name") == expected and snapshot["welcomed"] is True
    receipt, update = c.wa.sent
    assert receipt["url"] == PAGE and update["text"] == "Hi! Your order is confirmed."
    event_message = c.model.inputs[0][-1].content
    assert "This chat starts from a paid order" in event_message
    for text in (ORDER, "Burger Nation", "Delivery", "Cheese Burger", "Service charge: £0.99",
                 "Delivery fee: £2.50", "Payment received (hold placed): £22.39", PAGE):
        assert text in event_message
    assert "020 9999 8888" not in event_message
    if expected:
        assert expected in c.model.inputs[0][0].content
    assert finished(c, ticket) == [True]
    c.model.responses = iter([call("send_options", text="Hello again.")])
    await deliver(c.app, c.wa, "Thanks", mid="next")
    assert (await c.graph.threads.current(PHONE)) == c.thread
    assert c.wa.sent[-1]["text"] == "Hello again."


async def test_failed_previous_checkpoint_falls_back(monkeypatch):
    c = await chat(call("update_customer", message="Your order is confirmed."), paid=True)
    ticket = event(c.db, c.thread, 1, name="waiting_for_restaurant", started=True, update_due=True)
    c.db.claims[ticket].update(previous_thread_id="unavailable", customer_name="Alex")
    original = c.graph.snapshot

    async def snapshot(thread):
        if thread == "unavailable":
            raise RuntimeError("checkpoint unavailable")
        return await original(thread)

    monkeypatch.setattr(c.graph, "snapshot", snapshot)
    await c.graph.services.progress.order_event(ticket, c.graph)
    assert (await c.graph.snapshot(c.thread))["wa_name"] == "Alex"
    assert len(c.wa.sent) == 2 and finished(c, ticket) == [True]
