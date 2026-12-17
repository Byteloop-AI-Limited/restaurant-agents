"""P2: agent-run order events, the payment receipt, threading, fallback, release and the event lock scope."""

import asyncio
import time
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

from ordelo_wa_agent import graph as graph_module
from ordelo_wa_agent.graph import RunContext, order_record
from ordelo_wa_agent.progress import TRACK_BUTTON

from test_app import BASE, PHONE, FakeModel, build, call, deliver, runner
from test_conversation import ORDER, ClaimDb, event, state

PAGE = f"{BASE}/town/orpington/orders/{ORDER}"
FINDER = f"{BASE}/orders/find"
TOKEN = "K" * 43
UPDATE = "The restaurant is preparing your food."
RECEIPT = {
    "order_number": ORDER, "restaurant": "Burger Nation", "mode": "delivery", "kind": "full",
    "state": "waiting_for_restaurant", "authorised_at": "2026-12-08T18:00:00Z",
    "items": [{"product_name": "Cheese Burger", "quantity": 2, "price": 7.5, "modifications": ["No onion"]}],
    "service_charge": 0.99, "delivery_fee": 2.5, "small_order_fee": None, "final_order_value": 22.39,
}


class ReceiptDb(ClaimDb):
    """Fakes the once-only ordelo_wa_receipt row shared by ordelo_wa_receipt_claim and ordelo_wa_redeem_invitation."""

    def __init__(self, *, paid=True, invitation=None, town=None):
        super().__init__()
        self.paid, self.invitation, self.receipt_claimed, self.town = paid, invitation, False, town

    def _take(self):
        if not self.paid or self.receipt_claimed:
            return None
        self.receipt_claimed = True
        return {**RECEIPT, "town": self.town}

    def rpc(self, name, args):
        if name == "ordelo_wa_receipt_claim":
            self.requests.append((name, args))
            if self.receipt_claimed:
                data = {"result": "already_sent"}
            else:
                payload = self._take()
                data = {"result": "claimed", **payload} if payload else {"result": "not_paid"}
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=data))
        if name == "ordelo_wa_redeem_invitation":
            self.requests.append((name, args))
            data = dict(self.invitation) if self.invitation else None
            if data and (receipt := self._take()):
                data["receipt"] = receipt
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=data))
        return super().rpc(name, args)


async def chat(*replies, paid=False, seed=None, invitation=None, town=None):
    db = ReceiptDb(paid=paid, invitation=invitation, town=town)
    model = FakeModel(*replies)
    app, wa = build(db=db, model=model)
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    await graph.run(RunContext(PHONE, thread), persist_only=True, state_update_dict={"welcomed": True, **(seed or {})})
    return SimpleNamespace(app=app, wa=wa, db=db, model=model, graph=graph, thread=thread)


async def fire(c, version, *, name="preparing", update_due=True, town="orpington", order_number=ORDER):
    ticket = event(c.db, c.thread, version, update_due=update_due, name=name, order_number=order_number)
    c.db.claims[ticket]["town"] = town
    await c.graph.services.progress.order_event(ticket, c.graph)
    return ticket


def finished(c, ticket):
    return [row["p_accepted"] for row in c.db.finished if row["p_ticket"] == ticket]


def system_texts(snapshot):
    return [msg.content for msg in snapshot["messages"] if isinstance(msg, SystemMessage)]


def receipts(wa):
    return [sent for sent in wa.sent if "Payment received (hold placed)" in sent.get("text", "")]


CONTACT = "For any further updates, please call Burger Nation on 01689 123456."
READY = "Your order will be ready to collect at 14:26 UK time. " + CONTACT


async def collection_fire(c, version=1, *, milestone=None, due=True, started=False, phone="01689 123456",
                          name="Burger Nation", order=ORDER):
    milestone = milestone or {"state": "preparing", "collection": True, "pickup": "14:26"}
    ticket = event(c.db, c.thread, version, update_due=due, name=milestone["state"], started=started,
                   order_number=order)
    c.db.claims[ticket].update(milestone=milestone, restaurant_name=name)
    if phone is not None:
        c.db.claims[ticket]["restaurant_phone"] = phone
    await c.graph.services.progress.order_event(ticket, c.graph)
    return ticket


@pytest.mark.parametrize("model_sends", [True, False])
async def test_collection_ready_at_releases_after_model_or_fallback(model_sends):
    c = await chat(call("update_customer", message=READY) if model_sends else AIMessage(content="No tool"))
    ticket = await collection_fire(c)
    snapshot = await state(c.app)
    assert c.wa.sent[-1]["text"] == READY
    assert READY in c.model.inputs[0][-1].content
    assert snapshot["linked_orders"][ORDER]["flags"]["released"] is True
    assert snapshot["retain_thread"] is False and finished(c, ticket) == [True]


async def test_collection_send_failure_does_not_release():
    c = await chat(call("update_customer", message=READY))
    async def fail(**kwargs):
        raise RuntimeError("ambiguous")
    c.wa.send_message = fail
    ticket = await collection_fire(c)
    snapshot = await state(c.app)
    assert not snapshot["linked_orders"][ORDER]["flags"]["released"]
    assert snapshot["retain_thread"] and finished(c, ticket) == [False]


async def test_collection_not_due_and_accepted_without_pickup_do_not_release():
    c = await chat(AIMessage(content="No tool"))
    await collection_fire(c, due=False)
    assert (await state(c.app))["retain_thread"] is True
    await collection_fire(c, 2, milestone={"state": "accepted", "collection": True})
    assert c.wa.sent[-1]["text"] == UPDATE
    assert not (await state(c.app))["linked_orders"][ORDER]["flags"]["released"]


async def test_invalid_pickup_does_not_release():
    c = await chat(AIMessage(content="No tool"))
    await collection_fire(c, milestone={"state": "preparing", "collection": True, "pickup": "99:99"})
    assert c.wa.sent[-1]["text"] == UPDATE
    assert (await state(c.app))["retain_thread"]


async def test_collection_ready_and_later_versions_preserve_release():
    c = await chat(AIMessage(content="No tool"), AIMessage(content="No tool"))
    await collection_fire(c)
    await collection_fire(c, 2, due=False)
    assert not (await state(c.app))["retain_thread"]
    await collection_fire(c, 3, milestone={"state": "ready_for_collection", "collection": True})
    assert c.wa.sent[-1]["text"] == "Your order is ready to collect. " + CONTACT
    snapshot = await state(c.app)
    assert snapshot["linked_orders"][ORDER]["flags"]["released"] and not snapshot["retain_thread"]


async def test_collection_release_keeps_other_delivery_retained():
    other = "BNAT-WXYZ-34"
    c = await chat(AIMessage(content="No tool"), seed={"linked_orders": {
        other: order_record(other, {"state": "preparing", "collection": False}, 1)}})
    await collection_fire(c)
    snapshot = await state(c.app)
    assert snapshot["linked_orders"][ORDER]["flags"]["released"] and snapshot["retain_thread"]
    await fire(c, 2, name="delivered", update_due=False, order_number=other)
    assert not (await state(c.app))["retain_thread"]


async def test_collection_release_survives_a_failed_model_run():
    c = await chat(RuntimeError("model down"))
    ticket = await collection_fire(c)
    snapshot = await state(c.app)
    assert c.wa.sent[-1]["text"] == READY
    assert snapshot["linked_orders"][ORDER]["flags"]["released"] is True
    assert snapshot["linked_orders"][ORDER]["version"] == 1
    assert snapshot["retain_thread"] is False and finished(c, ticket) == [True]


@pytest.mark.parametrize("phone,name,contact", [
    (None, "Burger Nation", "please contact the restaurant."),
    ("call us", "Burger Nation", "please contact the restaurant."),
    ("01689 123456", None, "please call the restaurant on 01689 123456."),
])
async def test_collection_contact_fallbacks(phone, name, contact):
    c = await chat(AIMessage(content="No tool"))
    await collection_fire(c, phone=phone, name=name)
    assert c.wa.sent[-1]["text"].endswith(contact)
    assert not (await state(c.app))["retain_thread"]


async def test_paid_start_requires_contact_verbatim_and_fallback_sends_it():
    c = await chat(AIMessage(content="No tool"))
    await collection_fire(c, started=True, milestone={"state": "ready_for_collection", "collection": True})
    assert f'Include this sentence verbatim: "{CONTACT}"' in c.model.inputs[0][-1].content
    assert c.wa.sent[-1]["text"].endswith("Your order is ready to collect. " + CONTACT)
    assert not (await state(c.app))["retain_thread"]


@pytest.mark.parametrize("name", ["rider_assigned", "on_its_way"])
async def test_delivery_never_releases_or_adds_contact(name):
    c = await chat(AIMessage(content="No tool"))
    await collection_fire(c, milestone={"state": name, "collection": False, "pickup": "14:26"})
    assert "For any further updates" not in c.wa.sent[-1]["text"]
    snapshot = await state(c.app)
    assert snapshot["retain_thread"] and not snapshot["linked_orders"][ORDER]["flags"]["released"]


async def test_stale_turn_runs_after_collection_release():
    c = await chat(AIMessage(content="No tool"), call("terminate_conversation"))
    await collection_fire(c)
    assert not (await state(c.app))["retain_thread"]
    await c.graph.stale_turn(c.thread, PHONE, "The chat is stale.")
    assert len(c.model.inputs) == 2


async def test_payment_event_sends_the_receipt_once_then_a_threaded_update():
    c = await chat(call("update_customer", message="We're waiting for the restaurant to accept your order."),
                   call("update_customer", message=UPDATE), paid=True)
    ticket = await fire(c, 1, name="waiting_for_restaurant")
    receipt, update = c.wa.sent
    assert (receipt["url"], receipt["button"]) == (PAGE, TRACK_BUTTON) and "reply_to_message_id" not in receipt
    text = receipt["text"]
    assert text.startswith(f"Order {ORDER}\nBurger Nation\nDelivery\n") and "STOP" not in text
    assert "2 × Cheese Burger  –  £15.00" in text and "No onion" in text
    assert "Service charge: £0.99" in text and "Delivery fee: £2.50" in text and "Small order fee" not in text
    assert "Payment received (hold placed): £22.39" in text and "charged" not in text.lower()
    assert update == {"to": PHONE, "text": "We're waiting for the restaurant to accept your order.",
                      "reply_to_message_id": "wamid.sent1"}
    assert "STOP" not in update["text"]
    snapshot = await state(c.app)
    assert (snapshot["order_number"], snapshot["reply_to_msg_id"]) == (ORDER, "wamid.sent1")
    assert f"Payment receipt sent: {text}" in system_texts(snapshot)
    # The agent sees the receipt facts on the event turn, and only update_customer is bound.
    assert any(f"Payment receipt sent: {text}" == msg.content for msg in c.model.inputs[0])
    assert set(c.model.tools) == {"update_customer"}
    assert finished(c, ticket) == [True]
    later = await fire(c, 2)
    assert c.wa.sent[-1] == {"to": PHONE, "text": UPDATE, "reply_to_message_id": "wamid.sent1"}
    assert len(receipts(c.wa)) == 1 and len(c.wa.sent) == 3 and finished(c, later) == [True]


async def test_due_event_is_one_threaded_model_written_send():
    c = await chat(call("update_customer", message=UPDATE),
                   seed={"order_number": ORDER, "reply_to_msg_id": "wamid.receipt"})
    ticket = await fire(c, 1)
    assert c.wa.sent == [{"to": PHONE, "text": UPDATE, "reply_to_message_id": "wamid.receipt"}]
    assert len(c.model.inputs) == 1 and finished(c, ticket) == [True]
    event_turn = c.model.inputs[0][-1]
    assert isinstance(event_turn, SystemMessage) and event_turn.content.startswith("Order event (delivery): " + UPDATE)
    assert (await state(c.app))["linked_orders"][ORDER]["version"] == 1


async def test_update_customer_ends_the_run_without_a_second_model_call():
    c = await chat(call("update_customer", message=UPDATE))
    await fire(c, 1)
    assert len(c.model.inputs) == 1
    tail = (await state(c.app))["messages"][-2:]
    assert isinstance(tail[0], ToolMessage) and tail[0].content == f"Authoritative update sent to customer: {UPDATE}"
    assert isinstance(tail[1], AIMessage) and tail[1].content.startswith("/DoNotRespond:")
    # RT cleanup_before_model parity: the next model input never carries the /DoNotRespond: marker.
    c.model.responses = iter([call("send_options", text="Still cooking.")])
    await deliver(c.app, c.wa, "Any news?", mid="w2")
    assert not any(isinstance(msg, AIMessage) and str(msg.content).startswith("/DoNotRespond:")
                   for msg in c.model.inputs[-1])


@pytest.mark.parametrize("reply", [
    RuntimeError("model down"), AIMessage(content="Your food is cooking."), call("send_menu_link", town="orpington"),
])
async def test_no_send_attempted_sends_one_fallback(reply):
    c = await chat(reply, seed={"order_number": ORDER, "reply_to_msg_id": "wamid.receipt"})
    ticket = await fire(c, 1)
    assert c.wa.sent == [{"to": PHONE, "text": UPDATE, "reply_to_message_id": "wamid.receipt"}]
    snapshot = await state(c.app)
    assert system_texts(snapshot)[-1] == f"Already sent to the customer: {UPDATE}"
    assert not any(isinstance(msg, AIMessage) and msg.content == "Your food is cooking." for msg in snapshot["messages"])
    assert finished(c, ticket) == [True]


async def test_event_model_call_is_bounded(monkeypatch):
    assert graph_module.MODEL_TIMEOUT == 20

    class SlowModel(FakeModel):
        async def ainvoke(self, messages):
            self.inputs.append(messages)
            await asyncio.sleep(5)

    monkeypatch.setattr(graph_module, "MODEL_TIMEOUT", 0.01)
    db = ReceiptDb(paid=False)
    app, wa = build(db=db, model=SlowModel())
    c = SimpleNamespace(app=app, wa=wa, db=db, graph=runner(app))
    c.thread = (await c.graph.threads.allocate(PHONE, touch=True))["thread_id"]
    ticket = await asyncio.wait_for(fire(c, 1), 2)
    assert wa.sent == [{"to": PHONE, "text": UPDATE}] and finished(c, ticket) == [True]


async def test_a_send_that_raises_gets_no_fallback_and_is_unconfirmed():
    c = await chat(call("update_customer", message=UPDATE))
    attempts = []

    async def failing(**kwargs):
        attempts.append(kwargs)
        raise RuntimeError("provider timeout")

    c.wa.send_message = failing
    ticket = await fire(c, 1)
    assert len(attempts) == 1 and attempts[0]["text"] == UPDATE
    assert finished(c, ticket) == [False] and len(c.model.inputs) == 1
    assert not any(text.startswith("Already sent") for text in system_texts(await state(c.app)))


async def test_a_receipt_send_that_raises_stops_the_ticket():
    c = await chat(call("update_customer", message=UPDATE), paid=True)
    attempts = []

    async def failing(**kwargs):
        attempts.append(kwargs)
        raise RuntimeError("provider timeout")

    c.wa.send_message = failing
    ticket = await fire(c, 1, name="waiting_for_restaurant")
    assert len(attempts) == 1 and "Payment received" in attempts[0]["text"]  # at most one ambiguous attempt
    assert c.model.inputs == [] and finished(c, ticket) == [False]


async def test_not_due_event_is_recorded_without_the_model():
    c = await chat()
    ticket = await fire(c, 1, update_due=False)
    assert c.model.inputs == [] and c.wa.sent == [] and finished(c, ticket) == [True]
    snapshot = await state(c.app)
    assert system_texts(snapshot)[-1].startswith("Order event (delivery): ")
    assert snapshot["linked_orders"][ORDER]["version"] == 1 and snapshot["retain_thread"] is True


async def test_terminal_event_releases_the_current_order_after_its_update():
    c = await chat(call("update_customer", message="Your order was delivered."),
                   seed={"order_number": ORDER, "reply_to_msg_id": "wamid.receipt"})
    await fire(c, 1, update_due=False)
    await fire(c, 2, name="delivered")
    assert c.wa.sent == [{"to": PHONE, "text": "Your order was delivered.", "reply_to_message_id": "wamid.receipt"}]
    snapshot = await state(c.app)
    assert snapshot["order_number"] is None and snapshot["reply_to_msg_id"] is None
    assert snapshot["retain_thread"] is False


async def test_terminal_event_for_another_order_keeps_the_current_pair():
    other = "BNAT-WXYZ-34"
    c = await chat(seed={"order_number": ORDER, "reply_to_msg_id": "wamid.receipt",
                         "linked_orders": {ORDER: order_record(ORDER, {"state": "preparing"}, 1)}})
    await fire(c, 1, name="delivered", update_due=False, order_number=other)
    snapshot = await state(c.app)
    assert (snapshot["order_number"], snapshot["reply_to_msg_id"]) == (ORDER, "wamid.receipt")
    assert snapshot["retain_thread"] is True


async def test_version_replay_changes_nothing():
    c = await chat(call("update_customer", message=UPDATE))
    await fire(c, 2)
    before = await state(c.app)
    for version in (2, 1):
        ticket = await fire(c, version, name="delivered")
        assert finished(c, ticket) == [False]
    assert len(c.wa.sent) == 1 and len(c.model.inputs) == 1
    after = await state(c.app)
    assert after["linked_orders"] == before["linked_orders"] and len(after["messages"]) == len(before["messages"])
    assert [name for name, _ in c.db.requests].count("ordelo_wa_receipt_claim") == 1


async def test_pending_stop_adds_nothing_to_event_sends():
    pending = {"scope": "order", "context": "wamid.stop", "expires": time.time() + 600, "yes": "y", "no": "n"}
    c = await chat(call("update_customer", message=UPDATE), call("send_options", text="Still cooking."),
                   seed={"pending_stop": pending})
    await fire(c, 1)
    assert c.wa.sent[-1]["text"] == UPDATE
    await deliver(c.app, c.wa, "Any news?", mid="w2")
    assert c.wa.sent[-1]["text"] == "Still cooking."


async def test_customer_turn_never_binds_or_runs_update_customer():
    c = await chat(call("update_customer", message="Your order was delivered."))
    await deliver(c.app, c.wa, "Is it delivered?", mid="w2")
    assert c.model.tools and "update_customer" not in c.model.tools
    assert c.wa.sent == []  # a hallucinated update_customer call is dropped on a customer turn
    assert not any(isinstance(msg, ToolMessage) for msg in (await state(c.app))["messages"])


async def test_invitation_after_payment_sends_exactly_one_receipt():
    c = await chat(call("update_customer", message=UPDATE), paid=True,
                   invitation={"order_number": ORDER, "state": "waiting_for_restaurant"})
    await deliver(c.app, c.wa, f"Get updates ORDELO-INV-{TOKEN}")
    receipt, = c.wa.sent
    assert (receipt["url"], receipt["button"]) == (FINDER, "Find order")  # no checkout town: the order finder
    assert "Payment received (hold placed): £22.39" in receipt["text"] and "STOP" not in receipt["text"]
    snapshot = await state(c.app)
    assert (snapshot["order_number"], snapshot["reply_to_msg_id"]) == (ORDER, "wamid.sent1")
    assert snapshot["retain_thread"] is True and c.model.inputs == []
    await deliver(c.app, c.wa, f"Get updates ORDELO-INV-{TOKEN}", mid="w2")
    assert c.wa.sent[-1]["text"].startswith("Order updates are now on in this chat.")
    ticket = await fire(c, 1)
    assert c.wa.sent[-1] == {"to": PHONE, "text": UPDATE, "reply_to_message_id": "wamid.sent1"}
    assert len(receipts(c.wa)) == 1 and finished(c, ticket) == [True]


async def test_event_lock_covers_only_the_claim():
    c = await chat(call("update_customer", message=UPDATE))
    progress = c.graph.services.progress
    seen = {}
    rpc = c.db.rpc

    def watched(name, args):
        if name == "ordelo_wa_order_event_claim":
            seen["claim"] = progress._event_lock.locked()
        return rpc(name, args)

    c.db.rpc = watched
    ainvoke = c.model.ainvoke

    async def model_call(messages):
        seen["model"] = (progress._event_lock.locked(), c.graph._locks[PHONE].locked())
        return await ainvoke(messages)

    c.model.ainvoke = model_call
    await fire(c, 1)
    assert seen == {"claim": True, "model": (False, True)}


async def test_invitation_receipt_with_checkout_town_is_a_track_order_card():
    c = await chat(paid=True, town="orpington", invitation={"order_number": ORDER, "state": "waiting_for_restaurant"})
    await deliver(c.app, c.wa, f"Get updates ORDELO-INV-{TOKEN}")
    receipt, = c.wa.sent
    assert (receipt["url"], receipt["button"]) == (PAGE, TRACK_BUTTON)
    assert (await state(c.app))["order_pages"] == {ORDER: PAGE}


async def test_customer_reply_after_the_receipt_is_plain_text_quoting_it():
    # WhatsApp shows no quote bubble on a URL card, so the reply drops Track order (it is on the receipt, Q6).
    c = await chat(call("update_customer", message=UPDATE), AIMessage(content="I don't have a time yet."), paid=True)
    await fire(c, 1)
    await deliver(c.app, c.wa, "when will they accept?", mid="wamid.in1")
    assert c.wa.sent[-1] == {"to": PHONE, "text": "I don't have a time yet.", "reply_to_message_id": "wamid.sent1"}


async def test_wake_settles_before_claiming(monkeypatch):
    # The claim snapshots the milestone, so settling first folds accept + its pickup write into one update.
    from ordelo_wa_agent import progress as progress_module
    c = await chat(call("update_customer", message=UPDATE))
    order = []
    monkeypatch.setattr(progress_module, "EVENT_SETTLE", 4)

    async def fake_sleep(seconds):
        order.append(("sleep", seconds))
    monkeypatch.setattr(progress_module.asyncio, "sleep", fake_sleep)
    real_rpc = c.graph.services.progress.rpc

    async def rpc(name, **kwargs):
        order.append(("rpc", name))
        return await real_rpc(name, **kwargs)
    monkeypatch.setattr(c.graph.services.progress, "rpc", rpc)
    await fire(c, 1)
    assert order[:2] == [("sleep", 4), ("rpc", "ordelo_wa_order_event_claim")]
