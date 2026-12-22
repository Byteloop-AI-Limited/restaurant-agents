"""Support escalation RPC tests, order scope, wording, and customer tool bindings.
  Functions/Classes
    . SupportDb
  Key Functions:
    . test_bound_tools_are_the_previous_list_plus_escalation - covers the complete mutating customer tool set
"""

import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from ordelo_wa_agent.graph import PROMPT, READ_ONLY_TOOLS, RunContext, order_record
from ordelo_wa_agent.support_tools import CATEGORIES, escalate

from test_app import PHONE, FakeModel, build, call, deliver, runner
from test_conversation import ORDER, ClaimDb, event, wake
from test_in_progress import EVENT_UPDATE
from test_support_conversation import OLD_TOOLS

OTHER_ORDER = "SFCS-WXYZ-99"
UNLINKED = "STRK-ZZZZ-00"


class SupportDb(ClaimDb):
    def __init__(self, result=None, error=None):
        super().__init__()
        self.result = result or {"result": "raised", "case_id": "c1", "recipients": 2}
        self.error = error

    def rpc(self, name, args):
        if name == "ordelo_wa_support_raise":
            self.requests.append((name, args))
            if self.error:
                raise self.error
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.result))
        return super().rpc(name, args)

    @property
    def raised(self):
        return [args for name, args in self.requests if name == "ordelo_wa_support_raise"]


async def chat(*replies, db=None, seed=None, orders=(ORDER,)):
    db = db or SupportDb()
    model = FakeModel(*replies)
    app, wa = build(db=db, model=model)
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    linked = {number: order_record(number, {"state": "preparing"}) for number in orders}
    await graph.run(RunContext(PHONE, thread), persist_only=True,
                    state_update_dict={"welcomed": True, "linked_orders": linked, **(seed or {})})
    return SimpleNamespace(app=app, wa=wa, db=db, model=model, graph=graph)


def tool_result(model, name="call_escalate_to_overwatch"):
    message = next(m for m in model.inputs[-1] if isinstance(m, ToolMessage) and m.tool_call_id == name)
    return json.loads(message.content)


def escalate_call(**args):
    return call("escalate_to_overwatch", **args)


def done(text="Done."):
    return call("send_options", text=text)


async def test_tool_passes_verified_sender_order_category_and_summary():
    c = await chat(escalate_call(category="cancellation_request", summary="  wants   to cancel\nplease ",
                                 order_number=f" {ORDER.lower()} "), done())
    await deliver(c.app, c.wa, "cancel my order")
    assert c.db.raised == [{"p_sender": PHONE, "p_order_number": ORDER,
                            "p_category": "cancellation_request", "p_summary": "wants to cancel please"}]
    assert tool_result(c.model) == {"result": "raised", "order_number": ORDER, "category": "cancellation_request"}


async def test_summary_is_optional_and_capped_at_300():
    c = await chat(escalate_call(category="human_request"), done())
    await deliver(c.app, c.wa, "I want a human")
    assert c.db.raised[0]["p_summary"] is None
    c = await chat(escalate_call(category="other", summary="x" * 500), done())
    await deliver(c.app, c.wa, "help")
    assert c.db.raised[0]["p_summary"] == "x" * 300


async def test_order_defaults_to_selected_then_only_open_order_then_none():
    c = await chat(escalate_call(category="late_delivery"), done(), orders=(ORDER, OTHER_ORDER),
                   seed={"selected_order": OTHER_ORDER})
    await deliver(c.app, c.wa, "it is late")
    assert c.db.raised[0]["p_order_number"] == OTHER_ORDER
    c = await chat(escalate_call(category="late_delivery"), done())
    await deliver(c.app, c.wa, "it is late")
    assert c.db.raised[0]["p_order_number"] == ORDER
    c = await chat(escalate_call(category="human_request"), done(), orders=())
    await deliver(c.app, c.wa, "a human please")
    assert c.db.raised[0]["p_order_number"] is None
    assert tool_result(c.model)["order_number"] is None


async def test_two_open_orders_without_selection_send_no_order():
    c = await chat(escalate_call(category="human_request"), done(), orders=(ORDER, OTHER_ORDER))
    await deliver(c.app, c.wa, "a human please")
    assert c.db.raised[0]["p_order_number"] is None


async def test_order_not_linked_to_chat_is_refused_before_any_rpc():
    c = await chat(escalate_call(category="cancellation_request", order_number=UNLINKED), done())
    await deliver(c.app, c.wa, f"cancel {UNLINKED}")
    assert c.db.raised == []
    assert tool_result(c.model) == {"result": "no_access", "order_number": None,
                                    "category": "cancellation_request"}


@pytest.mark.parametrize("result", ["raised", "reminded", "recent", "unavailable", "no_access", "invalid"])
async def test_every_rpc_result_reaches_the_model_unchanged(result):
    db = SupportDb({"result": result, "raised_at": "2026-12-07T14:05:00Z"})
    c = await chat(escalate_call(category="refund_request"), done(), db=db)
    await deliver(c.app, c.wa, "refund me")
    got = tool_result(c.model)
    assert got["result"] == result and got["category"] == "refund_request"
    assert got.get("raised_at") == ("14:05" if result == "recent" else None)  # winter: UK time is UTC
    assert "phone" not in json.dumps(got) and PHONE not in json.dumps(got)


@pytest.mark.parametrize("db", [
    lambda: SupportDb(error=RuntimeError("secret boom")), lambda: SupportDb({"result": "weird"}),
    lambda: SupportDb({"result": None}), ])
async def test_failures_and_unknown_results_map_to_error(db):
    c = await chat(escalate_call(category="other"), done(), db=db())
    await deliver(c.app, c.wa, "help")
    got = tool_result(c.model)
    assert got["result"] == "error"
    assert "boom" not in json.dumps(got)


async def test_error_result_is_not_retried():
    c = await chat(escalate_call(category="other"), done(), db=SupportDb(error=RuntimeError("down")))
    await deliver(c.app, c.wa, "help")
    assert len(c.db.raised) == 1 and tool_result(c.model)["result"] == "error"


async def test_invalid_category_is_refused_before_any_rpc():
    class Progress:
        async def rpc(self, *_a, **_k):
            raise AssertionError("no RPC expected")

    got = await escalate(Progress(), PHONE, "bogus", None, None, linked=set(), selected=None, tracked=None)
    assert got == {"result": "invalid", "order_number": None, "category": "bogus"}


def test_category_enum_matches_the_contract():
    assert CATEGORIES == {"human_request", "cancellation_request", "missing_delivery", "late_delivery",
                          "wrong_or_missing_items", "food_quality", "address_change", "refund_request",
                          "payment_issue", "restaurant_unreachable", "other"}


async def test_bound_tools_are_the_previous_list_plus_escalation():
    model = FakeModel(call("send_welcome_message"))
    app, wa = build(model=model)
    await deliver(app, wa, "Hi")
    assert list(model.tools) == [*OLD_TOOLS, "escalate_to_overwatch", "update_delivery_instructions",
                                 "share_rider_location", "send_receipt"]


async def test_event_only_binding_is_unchanged():
    db = ClaimDb()
    model = FakeModel(call("send_welcome_message"), call("update_customer", message=EVENT_UPDATE))
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "Hi")
    wake(app, event(db, await runner(app).threads.current(PHONE), 1, update_due=True, name="preparing"))
    assert list(model.tools) == ["update_customer"]


async def test_hallucinated_escalation_on_an_event_turn_is_dropped():
    db = SupportDb()
    model = FakeModel(call("send_welcome_message"), AIMessage(content="", tool_calls=[
        {"name": "escalate_to_overwatch", "args": {"category": "other"}, "id": "x"}]))
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "Hi")
    wake(app, event(db, await runner(app).threads.current(PHONE), 1, update_due=True, name="preparing"))
    assert db.raised == []


def test_escalation_is_mutating_not_read_only():
    assert "escalate_to_overwatch" not in READ_ONLY_TOOLS


async def test_escalation_paired_with_a_read_is_deferred_then_runs_once():
    pair = AIMessage(content="", tool_calls=[
        {"name": "order_status", "args": {}, "id": "read"},
        {"name": "escalate_to_overwatch", "args": {"category": "late_delivery"}, "id": "esc"}])
    c = await chat(pair, escalate_call(category="late_delivery"), done("Passed on."))
    await deliver(c.app, c.wa, "it is late, get me help")
    assert len(c.db.raised) == 1  # the paired call was deferred, not run; the model re-issued it alone
    deferred = next(m for m in c.model.inputs[1] if isinstance(m, ToolMessage) and m.tool_call_id == "esc")
    assert "re-issue" in deferred.content.lower()
    assert [row["text"] for row in c.wa.sent][-1] == "Passed on."


async def test_two_escalations_in_one_step_raise_once():
    two = AIMessage(content="", tool_calls=[
        {"name": "escalate_to_overwatch", "args": {"category": "other"}, "id": "a"},
        {"name": "escalate_to_overwatch", "args": {"category": "human_request"}, "id": "b"}])
    c = await chat(two, done())
    await deliver(c.app, c.wa, "help")
    assert len(c.db.raised) == 1


WORDING = [
    "escalate_to_overwatch passes a case to our support team",
    "I've passed this to our support team",
    "never that a person\nhas joined",
    "or any call-back or response time",
    "Our support team already has this (raised at HH:MM)",
    "unavailable, error or invalid: say you couldn't reach support just now and give the restaurant_contact phone",
    "do not try again or escalate a failure",
    "no_access: say you cannot\nfind that order here and use the order finder",
    "send one reply afterwards, never a reply before the result",
    "Never mention riders for collection orders",
]
WHEN = [
    "an explicit request\nto cancel", "a request for a human", "never arrived (missing_delivery",
    "timing.long_since_pickup is true\nand the customer asks for help", "an actual request to change the\ndelivery address",
    "declines to call\nthe restaurant", "unknown or conflicting", "could not reach the restaurant",
]
WHEN_NOT = ["Do not escalate for frustration alone", 'questions such as "can I cancel?"', "small talk"]


def test_prompt_has_escalation_rules_and_keeps_rule_one():
    flat = " ".join(PROMPT.split())
    for rule in WORDING + WHEN + WHEN_NOT:
        assert " ".join(rule.split()) in flat, rule
    assert flat.startswith("You are the Ordelo WhatsApp assistant.")
    assert "Rule one: while the customer has an open order" in flat
    assert "no tool can do that yet" not in flat
    assert "Never say a human, the restaurant or support was told" not in flat
    assert "never say anyone was told or escalated" not in flat
    assert "Say saved, sent or raised only when a tool confirmed it" in flat
    for category in CATEGORIES - {"other"}:
        assert category in flat, category


def test_prompt_escalates_on_a_new_chat_and_promises_no_timing():
    from ordelo_wa_agent.graph import PROMPT
    flat = " ".join(PROMPT.split())
    assert "On a new chat, a support request still gets escalate_to_overwatch first in the same turn" in flat
    assert 'never "shortly", "soon" or any call-back or response time' in flat
