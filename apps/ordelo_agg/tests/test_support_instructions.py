"""Support instruction tool tests and customer mutating-tool binding checks.
  Functions/Classes
    . InstrDb
  Key Functions:
    . test_bound_tools_are_previous_plus_instructions_and_it_is_mutating
"""

import json
from types import SimpleNamespace

from langchain_core.messages import ToolMessage

from ordelo_wa_agent.graph import PROMPT, READ_ONLY_TOOLS, RunContext, order_record
from ordelo_wa_agent.progress import INSTRUCTIONS_SEEN
from ordelo_wa_agent.support_tools import update_instructions

from test_app import PHONE, FakeModel, build, call, deliver, runner
from test_conversation import ORDER, ClaimDb, event, wake
from test_support_conversation import OLD_TOOLS

OTHER = "SFCS-WXYZ-99"
RECEIPT = "wamid.RECEIPT"
ACK_KEY = "rider_instructions_acknowledged:2"


class InstrDb(ClaimDb):
    def __init__(self, data=None, error=None):
        super().__init__()
        self.data = data or {"result": "saved", "revision": 1, "rider_assigned": True}
        self.error = error

    def rpc(self, name, args):
        if name == "rider_instruction_save":
            self.requests.append((name, args))
            if self.error:
                raise self.error
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.data))
        return super().rpc(name, args)

    @property
    def saved(self):
        return [a for n, a in self.requests if n == "rider_instruction_save"]


async def chat(*replies, db=None, orders=(ORDER,), seed=None):
    db = db or InstrDb()
    model = FakeModel(*replies)
    app, wa = build(db=db, model=model)
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    linked = {n: order_record(n, {"state": "preparing"}) for n in orders}
    await graph.run(RunContext(PHONE, thread), persist_only=True,
                    state_update_dict={"welcomed": True, "linked_orders": linked, **(seed or {})})
    return SimpleNamespace(app=app, wa=wa, db=db, model=model)


def result_of(model):
    message = next(m for m in model.inputs[-1] if isinstance(m, ToolMessage))
    return json.loads(message.content)


def tool(**args):
    return call("update_delivery_instructions", **args)


async def test_tool_calls_rpc_with_verified_sender_and_trimmed_text():
    c = await chat(tool(text="  gate  code\n1234 ", order_number=f" {ORDER.lower()} "), call("send_options", text="ok"))
    await deliver(c.app, c.wa, "gate code 1234")
    assert c.db.saved == [{"p_sender": PHONE, "p_order_number": ORDER, "p_text": "gate code 1234"}]
    assert result_of(c.model) == {"result": "saved", "rider_assigned": True}


async def test_text_is_capped_at_300():
    c = await chat(tool(text="x" * 500), call("send_options", text="ok"))
    await deliver(c.app, c.wa, "hi")
    assert c.db.saved[0]["p_text"] == "x" * 300 and c.db.saved[0]["p_order_number"] == ORDER


async def test_unlinked_order_is_no_access_before_any_rpc():
    c = await chat(tool(text="gate 1", order_number="STRK-ZZZZ-00"), call("send_options", text="ok"))
    await deliver(c.app, c.wa, "hi")
    assert c.db.saved == []
    assert result_of(c.model) == {"result": "no_access", "rider_assigned": False}


async def test_empty_text_is_invalid_without_rpc():
    c = await chat(tool(text="   "), call("send_options", text="ok"))
    await deliver(c.app, c.wa, "hi")
    assert c.db.saved == []
    assert result_of(c.model)["result"] == "invalid"


async def test_default_order_is_selected_then_tracked():
    c = await chat(tool(text="door 2"), call("send_options", text="ok"), orders=(ORDER, OTHER), seed={"selected_order": OTHER})
    await deliver(c.app, c.wa, "hi")
    assert c.db.saved[0]["p_order_number"] == OTHER


async def test_every_rpc_result_maps_through_and_rider_assigned_only_on_saved():
    for rpc, expected in [
        ({"result": "saved", "rider_assigned": False}, {"result": "saved", "rider_assigned": False}),
        ({"result": "saved", "rider_assigned": True}, {"result": "saved", "rider_assigned": True}),
        ({"result": "unclear", "rider_assigned": True}, {"result": "unclear", "rider_assigned": False}),
        ({"result": "too_late"}, {"result": "too_late", "rider_assigned": False}),
        ({"result": "not_delivery"}, {"result": "not_delivery", "rider_assigned": False}),
        ({"result": "no_access"}, {"result": "no_access", "rider_assigned": False}),
        ({"result": "invalid"}, {"result": "invalid", "rider_assigned": False}),
        ({"result": "surprise"}, {"result": "error", "rider_assigned": False}),
        (None, {"result": "error", "rider_assigned": False}),
    ]:
        progress = SimpleNamespace(rpc=_fixed(rpc))
        out = await update_instructions(progress, PHONE, "gate", None, linked={ORDER}, selected=None, tracked=ORDER)
        assert out == expected


def _fixed(data):
    async def rpc(name, **kwargs):
        return data
    return rpc


async def test_rpc_failure_is_error():
    c = await chat(tool(text="gate"), call("send_options", text="ok"), db=InstrDb(error=RuntimeError("boom")))
    await deliver(c.app, c.wa, "hi")
    assert result_of(c.model) == {"result": "error", "rider_assigned": False}


def test_prompt_wording_rules():
    for needle in [
        "I've updated your delivery instructions for your rider.", "never say they were sent",
        "I've saved them; your rider will see them when they're assigned.",
        "Never say the rider has read",
        "NOT an instruction: use\nescalate_to_overwatch with address_change and never update_delivery_instructions",
        "unclear:", "offer to pass it to our support team", "too_late: the instructions can no longer be changed here",
        "restaurant_contact", "not_delivery", "no_access", "invalid or error",
    ]:
        assert needle in PROMPT, needle


async def test_bound_tools_are_previous_plus_instructions_and_it_is_mutating():
    model = FakeModel(call("send_welcome_message"))
    app, wa = build(model=model)
    await deliver(app, wa, "Hi")
    assert list(model.tools) == [*OLD_TOOLS, "escalate_to_overwatch", "update_delivery_instructions",
                                 "share_rider_location", "send_receipt"]
    assert "update_delivery_instructions" not in READ_ONLY_TOOLS
    assert "share_rider_location" not in READ_ONLY_TOOLS


async def test_event_only_binding_unchanged_and_hallucinated_call_dropped():
    from langchain_core.messages import AIMessage
    db = InstrDb()
    model = FakeModel(call("send_welcome_message"), AIMessage(content="", tool_calls=[
        {"name": "update_delivery_instructions", "args": {"text": "x"}, "id": "x"}]))
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "Hi")
    wake(app, event(db, await runner(app).threads.current(PHONE), 1, update_due=True, name="preparing"))
    assert list(model.tools) == ["update_customer"]
    assert db.saved == []


# ---- rider acknowledgement line ----

def ack_event(db, thread, version, *, order_number=ORDER, key=ACK_KEY, update_due=False):
    ticket = event(db, thread, version, order_number=order_number, update_due=update_due)
    db.claims[ticket]["events"] = [{"id": 9, "event_type": "rider_instructions_acknowledged", "event_key": key,
                                    "created_at": "2026-12-07T20:00:00Z"}]
    return ticket


async def ack_chat():
    c = await chat(seed={"order_number": ORDER, "reply_to_msg_id": RECEIPT})
    c.thread = await runner(c.app).threads.current(PHONE)
    return c


def seen(c):
    return [row for row in c.wa.sent if row.get("text") == INSTRUCTIONS_SEEN]


async def test_ack_event_sends_one_fixed_line_quoting_the_receipt_without_llm():
    c = await ack_chat()
    wake(c.app, ack_event(c.db, c.thread, 1))
    rows = seen(c)
    assert len(rows) == 1 and rows[0]["reply_to_message_id"] == RECEIPT
    assert c.model.inputs == []  # no model call
    assert c.db.finished[-1]["p_accepted"] is True
    history = [m.content for m in (await runner(c.app).snapshot(c.thread))["messages"]]
    assert any(INSTRUCTIONS_SEEN in text for text in history)


async def test_reclaim_of_same_event_is_silent_but_next_revision_speaks():
    c = await ack_chat()
    wake(c.app, ack_event(c.db, c.thread, 1))
    wake(c.app, ack_event(c.db, c.thread, 1))
    assert len(seen(c)) == 1
    wake(c.app, ack_event(c.db, c.thread, 2, key="rider_instructions_acknowledged:3"))
    assert len(seen(c)) == 2


async def test_ack_for_another_order_never_quotes_this_receipt():
    c = await chat(seed={"order_number": ORDER, "reply_to_msg_id": RECEIPT}, orders=(ORDER, OTHER))
    thread = await runner(c.app).threads.current(PHONE)
    wake(c.app, ack_event(c.db, thread, 1, order_number=OTHER, key="rider_instructions_acknowledged:1"))
    rows = seen(c)
    assert len(rows) == 1 and "reply_to_message_id" not in rows[0]


async def test_ordinary_event_sends_no_ack_line():
    c = await ack_chat()
    wake(c.app, event(c.db, c.thread, 1, update_due=False, name="preparing"))
    assert seen(c) == []


def test_prompt_keeps_earlier_instructions_when_adding():
    """Live 12 Dec (STRK-UBBT-32): 'knock, don't ring' replaced the saved 'blue porch box' instruction."""
    from ordelo_wa_agent.graph import PROMPT
    flat = " ".join(PROMPT.split())
    assert "Each call replaces the earlier instructions" in flat and "send both together" in flat


def test_prompt_not_delivery_does_not_invent_progress():
    """Live 12 Dec (STRK-JDEH-34): 'tell the rider to knock' on a collection order got 'is waiting for you to collect it'
    before the kitchen had marked it ready."""
    from ordelo_wa_agent.graph import PROMPT
    flat = " ".join(PROMPT.split())
    assert "never say it is ready or waiting unless those facts say so" in flat
    assert 'Bad: "Your order is waiting for you to collect it. There is no rider for collection orders."' in flat


async def test_not_delivery_carries_the_orders_own_collection_status():
    calls = []

    async def status(sender, order, *, now=None):
        calls.append((sender, order))
        return {"orders": [{"order_number": ORDER, "reply": "Your order will be ready to collect at 22:07."}]}

    progress = SimpleNamespace(rpc=_fixed({"result": "not_delivery"}), status=status)
    out = await update_instructions(progress, PHONE, "knock", None, linked={ORDER}, selected=None, tracked=ORDER)
    assert out == {"result": "not_delivery", "rider_assigned": False,
                   "collection_status": "Your order will be ready to collect at 22:07."}
    assert calls == [(PHONE, ORDER)]

    async def broken(*a, **k):
        raise RuntimeError("down")

    progress = SimpleNamespace(rpc=_fixed({"result": "not_delivery"}), status=broken)
    assert await update_instructions(progress, PHONE, "knock", None, linked={ORDER}, selected=None,
                                     tracked=ORDER) == {"result": "not_delivery", "rider_assigned": False}


async def test_reply_paired_with_a_save_waits_for_the_save():
    """Branch review 12 Dec (H1): send_options + update_delivery_instructions in one step used to run the send first,
    end the turn and never save. The save runs first; the reply is deferred and re-issued with the real result."""
    from langchain_core.messages import AIMessage
    both = AIMessage(content="", tool_calls=[
        {"name": "send_options", "args": {"text": "Done!"}, "id": "reply_first"},
        {"name": "update_delivery_instructions", "args": {"text": "knock"}, "id": "save_second"}])
    c = await chat(both, call("send_options", text="I've updated your delivery instructions for your rider."))
    await deliver(c.app, c.wa, "knock please")
    assert c.db.saved == [{"p_sender": PHONE, "p_order_number": ORDER, "p_text": "knock"}], (
        [r.get("text") for r in c.wa.sent], [(type(m).__name__, str(m.content)[:80]) for m in c.model.inputs[-1][-3:]], len(c.model.inputs))
    assert [row["text"] for row in c.wa.sent] == ["I've updated your delivery instructions for your rider."]
