"""Retire STOP (retire-stop-plan.md section 2): no STOP card or button; withdrawal is scoped by intent, works without
the model and is acknowledged only after its write. Old STOP Yes/No cards are still honoured (step 2.3 compat)."""

import re
import time
from types import SimpleNamespace

import pytest
from restaurant_agent_runtime.rest_agent.agent_wa_senders import CallbackButtonData

from ordelo_wa_agent import progress
from ordelo_wa_agent.consent import token_hash
from ordelo_wa_agent.graph import PROMPT, RunContext, stop_intent
from ordelo_wa_agent.send import drop_stop_instructions

from test_app import PHONE, FakeModel, build, call, deliver, runner
from test_conversation import ClaimDb, event, state, wake


def never_stop_ui(wa):
    """No outbound message carries a button titled STOP or tells the customer to reply STOP."""
    for sent in wa.sent:
        assert not re.search(r"reply\s+\W*stop", sent.get("text", ""), re.I), sent
        buttons = sent.get("buttons")
        titles = [button.title for button in buttons] if isinstance(buttons, list) else []
        assert not any("stop" in title.lower() for title in titles), sent
        assert "Yes or No" not in sent.get("text", "")


@pytest.mark.parametrize("text, intent", [
    ("STOP", "clarify"), ("stop.", "clarify"), ("Stop!", "clarify"), ("stop messages", "clarify"),
    ("no more messages please", "clarify"),
    ("No more offers", "marketing"), ("stop sending me promotions", "marketing"), ("Unsubscribe from marketing", "marketing"),
    ("I don't want any offers", "marketing"), ("please stop the marketing messages", "marketing"),
    ("opt out of offers", "marketing"),
    ("stop order updates", "order"), ("Stop updates", "order"), ("unsubscribe", "clarify"),
    ("Unsubscribe me", "clarify"), ("unsubscribe from order updates", "order"),
    ("stop my order", None), ("can you stop the delivery", None), ("I want to stop the order", None),
    ("stop sending offers but keep updates", "marketing"), ("no more messages about this order", "clarify"),
    ("turn off my updates", "order"), ("no more updates", "order"),
    ("stop all messages", "all"), ("Stop everything", "all"), ("stop all notifications", "all"),
    ("don't stop", None), ("please do not stop my updates", None), ("I do not want to stop updates", None),
    ("not stop the updates", None), ("don't cancel my order", None),
    ("where is my order?", None), ("what's the status of my updates", None), ("cancel my order", None),
    ("I don't see my discount code", None), ("how long until it arrives", None),
])
def test_stop_intent(text, intent):
    assert stop_intent(text) == intent


def test_prompt_never_tells_customers_to_reply_stop():
    assert "confirm_stop" not in PROMPT and "withdraw_marketing" in PROMPT
    assert "Never tell a customer to reply STOP" in PROMPT


@pytest.mark.parametrize("text, expected", [
    ("Your order is on its way.", "Your order is on its way."),
    ("Your order is on its way. Reply STOP to stop updates.", "Your order is on its way."),
    ("On its way!\n\nReply STOP to unsubscribe.", "On its way!"),
    ("On its way!\nreply with stop to opt out\nEnjoy.", "On its way!\nEnjoy."),
    ('Text "STOP" any time. Enjoy your meal.', "Enjoy your meal."),
    ("Send us STOP if you want to leave.", ""),
    ("We will stop at the shop. Send the order to stop by.", "We will stop at the shop. Send the order to stop by."),
    ("Track order\n\nSTOP to opt out", "Track order\n\nSTOP to opt out"),
])
def test_drop_stop_instructions(text, expected):
    assert drop_stop_instructions(text) == expected


async def test_bare_stop_asks_which_scope_with_no_write_card_or_model():
    db, model = ClaimDb(), FakeModel()
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "STOP")
    sent, = wa.sent
    assert sent == {"to": PHONE, "text": progress.STOP_CLARIFY}  # plain text: no buttons at all
    assert "stop offers from Ordelo" in sent["text"] and "stop all messages" in sent["text"]
    assert model.inputs == [] and not hasattr(db, "stops") and not hasattr(db, "withdrawals")
    assert [name for name, _ in db.requests if "stop" in name or "withdraw" in name] == []
    never_stop_ui(wa)


async def test_model_outage_stop_clarifies_and_order_events_still_run():
    db = ClaimDb()
    app, wa = build(db=db, model=FakeModel(RuntimeError("offline")))
    await deliver(app, wa, "STOP")
    assert [sent["text"] for sent in wa.sent] == [progress.STOP_CLARIFY]
    wake(app, event(db, await runner(app).threads.current(PHONE), 1, update_due=True))
    assert (await state(app))["retain_thread"]
    assert len(wa.sent) == 2 and not hasattr(db, "stops") and not hasattr(db, "withdrawals")
    never_stop_ui(wa)


@pytest.mark.parametrize("text", ["No more offers please", "stop the marketing", "Unsubscribe from promotions"])
@pytest.mark.parametrize("already", [False, True])
async def test_clear_marketing_request_withdraws_without_the_model(text, already):
    db, model = ClaimDb(), FakeModel(RuntimeError("must not run"))
    db.marketing_result = {"result": "withdrawn", "already": already}
    app, wa = build(db=db, model=model)
    await deliver(app, wa, text)
    assert db.withdrawals == ["ordelo_wa_marketing_withdraw"] and not hasattr(db, "stops")
    assert wa.sent == [{"to": PHONE, "text": progress.STOP_MARKETING}]
    assert "order updates carry on" in progress.STOP_MARKETING and model.inputs == []
    never_stop_ui(wa)


@pytest.mark.parametrize("result", [{"result": "invalid"}, None, {}, "withdrawn", RuntimeError("db down")])
async def test_failed_marketing_withdrawal_is_never_acknowledged(result):
    db = ClaimDb()
    db.marketing_result = result
    app, wa = build(db=db, model=FakeModel())
    await deliver(app, wa, "no more offers")
    assert [sent["text"] for sent in wa.sent] == [progress.STOP_FAILED]
    assert "buttons" not in wa.sent[0] and "Done" not in wa.sent[0]["text"]
    never_stop_ui(wa)


async def test_marketing_withdrawal_leaves_the_order_and_its_updates_alone():
    db = ClaimDb()
    app, wa = build(db=db, model=FakeModel(call("send_welcome_message"), RuntimeError("offline")))
    await deliver(app, wa, "Hi")
    wake(app, event(db, await runner(app).threads.current(PHONE), 1, update_due=True))
    before = await state(app)
    await deliver(app, wa, "no more offers", mid="w2")
    after = await state(app)
    assert after["linked_orders"] == before["linked_orders"] and after["retain_thread"] is True
    assert db.withdrawals and not hasattr(db, "stops")


@pytest.mark.parametrize("text", ["stop order updates", "Unsubscribe from updates", "stop updates"])
async def test_order_stop_runs_directly_without_a_card(text):
    db, model = ClaimDb(), FakeModel()
    app, wa = build(db=db, model=model)
    await deliver(app, wa, text)
    assert db.stops == ["ordelo_wa_stop"] and not hasattr(db, "withdrawals") and model.inputs == []
    ack, = wa.sent
    assert ack["text"] == progress.STOP and [button.title for button in ack["buttons"]] == ["Open menu"]
    never_stop_ui(wa)


async def test_stop_all_runs_the_dual_stop_directly_in_a_model_outage():
    db = ClaimDb()
    app, wa = build(db=db, model=FakeModel(RuntimeError("offline")))
    await deliver(app, wa, "Stop all messages")
    assert db.stops == ["ordelo_wa_dual_stop"] and wa.sent[-1]["text"] == progress.STOP_ALL
    never_stop_ui(wa)


@pytest.mark.parametrize("text, name", [("stop all messages", "ordelo_wa_dual_stop"), ("stop updates", "ordelo_wa_stop")])
async def test_failed_stop_gets_a_polite_reply_without_ack_or_retry_button(text, name):
    class Failing(ClaimDb):
        def rpc(self, rpc_name, args):
            if rpc_name == name:
                return SimpleNamespace(execute=lambda: (_ for _ in ()).throw(RuntimeError("down")))
            return super().rpc(rpc_name, args)

    app, wa = build(db=Failing(), model=FakeModel())
    await deliver(app, wa, text)
    assert wa.sent == [{"to": PHONE, "text": progress.STOP_FAILED}]
    never_stop_ui(wa)


async def test_paraphrased_marketing_request_uses_the_model_tool():
    db = ClaimDb()
    model = FakeModel(call("send_welcome_message"), call("withdraw_marketing"))
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "Hi")
    await deliver(app, wa, "I'd rather you left me out of the special deals", mid="w2")
    assert "withdraw_marketing" in model.tools and "confirm_stop" not in model.tools
    assert db.withdrawals == ["ordelo_wa_marketing_withdraw"] and wa.sent[-1]["text"] == progress.STOP_MARKETING
    never_stop_ui(wa)


async def test_marketing_tool_failure_is_not_acknowledged():
    db = ClaimDb()
    db.marketing_result = {"result": "invalid"}
    app, wa = build(db=db, model=FakeModel(call("send_welcome_message"), call("withdraw_marketing")))
    await deliver(app, wa, "Hi")
    await deliver(app, wa, "leave me out of the special deals", mid="w2")
    assert wa.sent[-1]["text"] == progress.STOP_FAILED


@pytest.mark.parametrize("text", ["don't stop my updates", "Please do not stop", "where are my updates?"])
async def test_negated_and_status_questions_keep_their_existing_path(text):
    db = ClaimDb()
    model = FakeModel(call("send_welcome_message", answer="Your updates continue."))
    app, wa = build(db=db, model=model)
    await deliver(app, wa, text)
    assert len(model.inputs) == 1 and not hasattr(db, "stops") and not hasattr(db, "withdrawals")
    never_stop_ui(wa)


async def test_model_text_telling_the_customer_to_reply_stop_is_dropped_at_send():
    model = FakeModel(call("send_welcome_message"),
                      call("send_options", text="It is on its way.\n\nReply STOP to stop updates."))
    app, wa = build(model=model)
    await deliver(app, wa, "Hi")
    await deliver(app, wa, "Where is it?", mid="w2")
    assert wa.sent[-1]["text"] == "It is on its way."
    never_stop_ui(wa)


async def _issue_old_card(app, wa, scope, *, expires=None, context="wamid.card"):
    """Seed the checkpoint the way the retired stop_card did (state only) and return the Yes/No callback payloads."""
    await deliver(app, wa, "hello")
    graph = runner(app)
    thread = await graph.threads.current(PHONE)
    yes, no = "Y" * 24, "N" * 24
    pending = {"scope": scope, "yes": token_hash(yes).hex(), "no": token_hash(no).hex(), "context": context,
               "expires": expires or time.time() + 600}
    await graph.run(RunContext(PHONE, thread), persist_only=True, state_update_dict={"pending_stop": pending})
    return [CallbackButtonData(action="/OrdeloStop", token=token).model_dump_json() for token in (yes, no)]


async def _tap(app, wa, data, *, context="wamid.card", mid="tap"):
    update = SimpleNamespace(id=mid, from_user=SimpleNamespace(wa_id=PHONE), data=data,
                             reply_to_message=SimpleNamespace(message_id=context))
    await app.state.ordelo_wa_runtime.inbound.callback(wa, update)


@pytest.mark.parametrize("scope, name, ack", [
    ("all", "ordelo_wa_dual_stop", progress.STOP_ALL), ("order", "ordelo_wa_stop", progress.STOP)])
async def test_already_issued_card_yes_still_works_once(scope, name, ack):
    db = ClaimDb()
    app, wa = build(db=db, model=FakeModel(RuntimeError("offline")))
    yes, _ = await _issue_old_card(app, wa, scope)
    await _tap(app, wa, yes)
    assert db.stops == [name] and wa.sent[-1]["text"] == ack
    await _tap(app, wa, yes, mid="tap2")  # one use
    assert db.stops == [name]
    never_stop_ui(wa)


async def test_already_issued_card_no_keeps_updates_and_writes_nothing():
    db = ClaimDb()
    app, wa = build(db=db, model=FakeModel(RuntimeError("offline")))
    _, no = await _issue_old_card(app, wa, "all")
    await _tap(app, wa, no)
    assert wa.sent[-1]["text"] == "Your updates will continue." and not hasattr(db, "stops")
    assert not (await state(app)).get("pending_stop")


async def test_old_card_callbacks_keep_context_and_expiry_validation():
    db = ClaimDb()
    app, wa = build(db=db, model=FakeModel(RuntimeError("offline")))
    yes, _ = await _issue_old_card(app, wa, "all")
    await _tap(app, wa, yes, context="wamid.other")  # wrong quoted context
    await _tap(app, wa, CallbackButtonData(action="/OrdeloStop", token="Z" * 24).model_dump_json(), mid="t2")
    assert not hasattr(db, "stops")
    db2 = ClaimDb()
    app2, wa2 = build(db=db2, model=FakeModel(RuntimeError("offline")))
    yes2, _ = await _issue_old_card(app2, wa2, "all", expires=time.time() - 1)
    await _tap(app2, wa2, yes2)
    assert not hasattr(db2, "stops")


async def test_old_card_failure_has_no_retry_button_and_leaves_the_card_pending():
    class Failing(ClaimDb):
        def rpc(self, name, args):
            if name == "ordelo_wa_dual_stop":
                return SimpleNamespace(execute=lambda: SimpleNamespace(data={"result": "unavailable"}))
            return super().rpc(name, args)

    app, wa = build(db=Failing(), model=FakeModel(RuntimeError("offline")))
    yes, _ = await _issue_old_card(app, wa, "all")
    await _tap(app, wa, yes)
    assert wa.sent[-1] == {"to": PHONE, "text": progress.STOP_FAILED}
    assert (await state(app))["pending_stop"]["scope"] == "all"
    never_stop_ui(wa)


async def test_legacy_stop_button_replay_asks_instead_of_issuing_a_card():
    db = ClaimDb()
    app, wa = build(db=db, model=FakeModel())
    data = CallbackButtonData(action="/OrdeloOption", label="STOP").model_dump_json()
    await _tap(app, wa, data, context="wamid.old")
    assert [sent["text"] for sent in wa.sent] == [progress.STOP_CLARIFY] and not hasattr(db, "stops")
    never_stop_ui(wa)


@pytest.mark.parametrize("answer, name", [
    ("offers", "ordelo_wa_marketing_withdraw"), ("Just the offers please", "ordelo_wa_marketing_withdraw"),
    ("updates", "ordelo_wa_stop"), ("order updates", "ordelo_wa_stop"),
    ("all", "ordelo_wa_dual_stop"), ("Everything.", "ordelo_wa_dual_stop"),
])
async def test_short_answer_to_the_clarification_works_in_a_model_outage(answer, name):
    db = ClaimDb()
    db.marketing_result = {"result": "withdrawn", "already": False}
    app, wa = build(db=db, model=FakeModel(RuntimeError("offline")))
    await deliver(app, wa, "STOP")
    await deliver(app, wa, answer, mid="wamid.2")
    writes = getattr(db, "withdrawals", []) + getattr(db, "stops", [])
    assert writes == [name], writes
    assert wa.sent[0]["text"] == progress.STOP_CLARIFY and len(wa.sent) == 2
    never_stop_ui(wa)


async def test_short_answer_without_a_clarification_is_left_to_the_model():
    db = ClaimDb()
    app, wa = build(db=db, model=FakeModel(RuntimeError("offline")))
    await deliver(app, wa, "offers")
    assert not hasattr(db, "withdrawals") and not hasattr(db, "stops")


@pytest.mark.parametrize("text", [progress.STOP, progress.STOP_ALL, progress.STOP_MARKETING, progress.STOP_CLARIFY,
                                  progress.STOP_FAILED, "Your updates will continue."])
def test_outbound_guard_keeps_every_withdrawal_reply(text):
    assert drop_stop_instructions(text) == text
