"""Check-status model turns with offline order and WhatsApp fakes."""

from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage

from ordelo_wa_agent.graph import PROMPT, RunContext, button_payload, open_order, order_record

from test_app import PHONE, FakeModel, build, call, runner
from test_conversation import ClaimDb, state


def tap(data, mid="tap"):
    return SimpleNamespace(id=mid, from_user=SimpleNamespace(wa_id=PHONE, name="Priya"), data=data,
                           reply_to_message=None)


async def test_no_active_thread_check_status_sends_menu_and_does_not_retain():
    db = ClaimDb()
    model = FakeModel(call("order_status", all_orders=True), call("send_menu_link"))
    app, wa = build(db=db, model=model)
    await app.state.ordelo_wa_runtime.inbound.callback(
        wa, tap(button_payload("/OrdeloOption", label="Check status")))
    assert await runner(app).threads.current(PHONE)
    assert not (await state(app)).get("retain_thread")
    assert [b.title for b in wa.sent[0]["buttons"]] == ["Share location", "Browse towns"]
    assert len(model.inputs) == 2
    assert any(isinstance(m, HumanMessage) and m.content == "[Check status selected]" for m in model.inputs[0])


async def test_generic_tap_with_one_order_answers_status():
    db = ClaimDb()
    db.status = [{"order_number": "STRK-ABCD-12", "state": "preparing", "collection": False}]
    model = FakeModel(call("order_status"), call("send_options", text="Your order is preparing."))
    app, wa = build(db=db, model=model)
    await app.state.ordelo_wa_runtime.inbound.callback(
        wa, tap(button_payload("/OrdeloOption", label="Check status")))
    assert wa.sent[0]["text"] == "Your order is preparing."
    assert not wa.sent[0].get("buttons")
    assert [args["p_order_number"] for name, args in db.requests if name == "ordelo_wa_status"] == [None]


async def test_single_order_and_per_order_tap_use_model():
    db = ClaimDb()
    db.status = [{"order_number": "STRK-ABCD-12", "state": "preparing", "collection": False}]
    model = FakeModel(call("order_status", order_number="STRK-ABCD-12"),
                      call("send_options", text="STRK-ABCD-12 is being prepared.", options=["Check status"]))
    app, wa = build(db=db, model=model)
    await app.state.ordelo_wa_runtime.inbound.callback(
        wa, tap(button_payload("/OrdeloCheckStatus", order_number="STRK-ABCD-12")))
    assert wa.sent[0]["text"] == "STRK-ABCD-12 is being prepared."
    assert not wa.sent[0].get("buttons")
    assert any(isinstance(m, HumanMessage) and m.content == "[Check status selected: STRK-ABCD-12]"
               for m in model.inputs[0])
    assert [args["p_order_number"] for name, args in db.requests if name == "ordelo_wa_status"] == ["STRK-ABCD-12"]


@pytest.mark.parametrize("count", [2, 4, 12])
async def test_multiple_orders_send_per_order_choices(count):
    numbers = [f"STRK-ABCD-{i:02}" for i in range(count)]
    db = ClaimDb()
    db.status = [{"order_number": n, "state": "preparing", "collection": False} for n in numbers]
    model = FakeModel(call("order_status", all_orders=True),
                      call("send_options", text="Which order?", order_numbers=numbers))
    app, wa = build(db=db, model=model)
    await app.state.ordelo_wa_runtime.inbound.callback(
        wa, tap(button_payload("/OrdeloOption", label="Check status")))
    choices = wa.sent[0]["buttons"]
    rows = choices if count <= 3 else choices.sections[0].rows
    assert [row.title for row in rows] == numbers[:10]
    assert all('"/OrdeloCheckStatus"' in row.callback_data for row in rows)
    assert all(row.title != "Check status" for row in rows)
    model.responses = iter([call("order_status", order_number=numbers[0]),
                            call("send_options", text="That order is preparing.")])
    await app.state.ordelo_wa_runtime.inbound.callback(wa, tap(rows[0].callback_data, mid="selection"))
    assert wa.sent[-1]["text"] == "That order is preparing."
    assert not wa.sent[-1].get("buttons")


async def test_model_failure_new_thread_still_gets_menu():
    db = ClaimDb()
    app, wa = build(db=db, model=FakeModel(RuntimeError("offline")))
    await app.state.ordelo_wa_runtime.inbound.callback(
        wa, tap(button_payload("/OrdeloOption", label="Check status")))
    assert len(wa.sent) == 1 and await runner(app).threads.current(PHONE)
    assert not (await state(app)).get("retain_thread")
    assert [b.title for b in wa.sent[0]["buttons"]] == ["Share location", "Browse towns"]


async def test_unpaid_old_checkpoint_does_not_block_menu_or_select_open_order():
    db = ClaimDb()
    app, wa = build(db=db, model=FakeModel(call("send_menu_link")))
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    order = order_record("STRK-ABCD-12", {"state": "awaiting_payment"})
    order["flags"]["open"] = True  # old checkpoint
    snapshot = {"retain_thread": True, "linked_orders": {"STRK-ABCD-12": order}, "welcomed": True}
    assert open_order(snapshot) is None
    await graph.run(RunContext(PHONE, thread), persist_only=True, state_update_dict=snapshot)
    await graph.customer_turn(PHONE, "msg", "Priya", text="Show the menu")
    assert [b.title for b in wa.sent[0]["buttons"]] == ["Share location", "Browse towns"]


def test_prompt_payment_rule():
    assert "Do not offer to reorder or copy a basket" in PROMPT
    assert "Never send or mention a payment link" in PROMPT
