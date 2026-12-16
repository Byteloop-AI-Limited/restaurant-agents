"""Phase 0 B5: the receipt quote is chosen for each send and only quotes the receipt of the order it concerns."""

from types import SimpleNamespace

from langchain_core.messages import AIMessage

from ordelo_wa_agent.graph import RunContext
from test_app import PHONE, FakeModel, build, call, runner
from test_conversation import event, state
from test_order_event_run import RECEIPT, ReceiptDb

ORDER_A, ORDER_B = "BNAT-AAAA-11", "BNAT-BBBB-22"


class TwoReceiptDb(ReceiptDb):
    """Each order's ticket claims its own receipt (the base fake allows one receipt in total)."""

    def __init__(self):
        super().__init__(paid=True)
        self.order_of = {}
        self.receipted = set()

    def rpc(self, name, args):
        if name == "ordelo_wa_receipt_claim":
            self.requests.append((name, args))
            order = self.order_of[args["p_ticket"]]
            if order in self.receipted:  # once only per order
                data = {"result": "already_sent"}
            else:
                self.receipted.add(order)
                data = {"result": "claimed", **RECEIPT, "order_number": order, "town": None}
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=data))
        return super().rpc(name, args)


async def chat(*replies):
    db = TwoReceiptDb()
    model = FakeModel(*replies)
    app, wa = build(db=db, model=model)
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    await graph.run(RunContext(PHONE, thread), persist_only=True, state_update_dict={"welcomed": True})
    return SimpleNamespace(app=app, wa=wa, db=db, model=model, graph=graph, thread=thread)


async def fire(c, version, order, name="preparing"):
    ticket = event(c.db, c.thread, version, update_due=True, name=name, order_number=order)
    c.db.claims[ticket]["town"] = None
    c.db.order_of[ticket] = order
    await c.graph.services.progress.order_event(ticket, c.graph)


def update(text):
    return call("update_customer", message=text)


async def two_receipts():
    c = await chat(update("A is waiting."), update("B is waiting."), update("A is being prepared."))
    await fire(c, 1, ORDER_A, "waiting_for_restaurant")
    receipt_a_id = (await state(c.app))["reply_to_msg_id"]
    await fire(c, 1, ORDER_B, "waiting_for_restaurant")
    receipt_b_id = (await state(c.app))["reply_to_msg_id"]
    assert receipt_a_id != receipt_b_id
    return c, receipt_a_id, receipt_b_id


async def test_second_receipt_and_its_update_never_quote_the_first_order():
    c, receipt_a, receipt_b = await two_receipts()
    sent = c.wa.sent
    assert [row["text"] for row in sent if "Payment received" not in row.get("text", "")] == ["A is waiting.", "B is waiting."]
    quotes = [row.get("reply_to_message_id") for row in sent]
    # A receipt: unquoted; A update: quotes A receipt; B receipt: unquoted (stored order is A); B update: quotes B receipt.
    assert quotes == [None, receipt_a, None, receipt_b]


async def test_an_update_for_the_older_order_does_not_quote_the_newer_receipt():
    c, receipt_a, receipt_b = await two_receipts()
    await fire(c, 2, ORDER_A)  # stored receipt now belongs to order B
    last = c.wa.sent[-1]
    assert last["text"] == "A is being prepared." and "reply_to_message_id" not in last


async def test_status_reply_quotes_only_the_stored_orders_receipt():
    c, receipt_a, receipt_b = await two_receipts()
    c.db.status = [{"order_number": order, "state": "preparing", "collection": False, "pickup": None}
                   for order in (ORDER_A, ORDER_B)]
    before = len(c.wa.sent)
    await c.graph.customer_turn(PHONE, "tap-a", "Priya", check_status=True, check_order=ORDER_A)
    await c.graph.customer_turn(PHONE, "tap-b", "Priya", check_status=True, check_order=ORDER_B)
    for_a, for_b = c.wa.sent[before:]
    assert "reply_to_message_id" not in for_a
    assert for_b.get("reply_to_message_id") == receipt_b


async def test_model_reply_while_two_orders_are_open_never_quotes_an_ambiguous_receipt():
    c, receipt_a, receipt_b = await two_receipts()
    c.model.responses = iter([AIMessage(content="", tool_calls=[
        {"name": "send_options", "args": {"text": "Which order?"}, "id": "x"}])])
    from test_app import deliver
    await deliver(c.app, c.wa, "where is it?", mid="q1")
    assert c.wa.sent[-1]["text"] == "Which order?" and "reply_to_message_id" not in c.wa.sent[-1]


async def test_default_quote_applies_only_when_caller_does_not_choose():
    from ordelo_wa_agent.send import ThreadedSender, quote_for

    sent = []

    class Client:
        async def send_message(self, **kwargs):
            sent.append(kwargs)

    state = {"order_number": "A-1", "reply_to_msg_id": "wamid.A"}
    sender = ThreadedSender(Client(), state, default_quote=quote_for(state, "A-1"))
    await sender.send_message(to="x", text="about A")
    await sender.send_message(to="x", text="unquoted on purpose", reply_to_message_id=None)
    other = ThreadedSender(Client(), state, default_quote=quote_for(state, "B-2"))
    await other.send_message(to="x", text="about B")
    assert sent[0]["reply_to_message_id"] == "wamid.A"
    assert "reply_to_message_id" not in sent[1]
    assert "reply_to_message_id" not in sent[2]


async def test_invitation_for_another_order_never_quotes_the_tracked_orders_receipt():
    """Review H1: the turn's default quote (tracked order A) must not leak onto order B's redeem reply."""
    from test_app import PHONE, FakeModel, build, deliver, runner
    from test_redeem import TOKEN, RedeemDb
    from test_conversation import ORDER
    from ordelo_wa_agent.graph import RunContext, order_record

    other = "STRK-AAAA-01"
    assert other != ORDER
    db = RedeemDb(invitation={"order_number": ORDER, "state": "preparing"})
    app, wa = build(db=db, model=FakeModel())
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    await graph.run(RunContext(PHONE, thread), persist_only=True, state_update_dict={
        "welcomed": True, "order_number": other, "reply_to_msg_id": "wamid.A",
        "linked_orders": {other: order_record(other, {"state": "preparing"})}})
    await deliver(app, wa, f"Get updates ORDELO-INV-{TOKEN}")
    assert wa.sent and all("reply_to_message_id" not in row for row in wa.sent)
