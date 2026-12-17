"""Offline integration tests for the day-one peer/OrdeloAgent contract."""

from unittest.mock import AsyncMock

import pytest
from loguru import logger

from ordelo_wa_agent.graph import RunContext, order_record
from ordelo_wa_agent.progress import DELIVERY_CODE_FACT, HANDOVER, HANDOVER_INLINE, HANDOVER_NEW_RIDER
from test_app import PHONE, call
from test_conversation import ORDER, event, state
from test_order_event_run import chat, finished


async def assignment(c, version=1, *, milestone=None, dispatch=42, result=None):
    ticket = event(c.db, c.thread, version, update_due=True, name="rider_assigned")
    c.db.claims[ticket]["milestone"] = milestone or {"state": "rider_assigned", "rider": 42}
    c.db.claims[ticket]["dispatch_id"] = dispatch
    if result == "code":
        result = {"kind": "handover", "code": "683291", "destination": PHONE,
                  "order_number": ORDER, "chat_thread_id": c.thread, "thread_started": False}
    c.db.details[("ordelo_wa_handover_claim", ticket)] = result
    await c.graph.services.progress.order_event(ticket, c.graph)
    return ticket


@pytest.mark.parametrize("milestone,dispatch,expected", [
    ({"state": "rider_assigned", "rider": 42}, 99, "42"),
    ({"state": "on_its_way"}, 42, "42"),
    ({"state": "rider_assigned", "rider": 42, "rider_changed": True}, 42, "42"),
])
async def test_combined_send_is_an_agent_run_and_dispatch_scoped(milestone, dispatch, expected):
    # Owner, 17 Dec 2026: the agent sees the delivery code, writes the update and keeps the code in its history.
    c = await chat(call("update_customer", message="Rider update."), seed={"last_update_text": {ORDER: "old"}})
    logs = []
    sink = logger.add(lambda message: logs.append(str(message)))
    try:
        ticket = await assignment(c, milestone=milestone, dispatch=dispatch, result="code")
    finally:
        logger.remove(sink)
    calls = [args for name, args in c.db.requests if name == "ordelo_wa_handover_claim"]
    assert calls == [{"p_ticket": ticket, "p_dispatch_id": expected}]
    assert finished(c, ticket) == [True] and len(c.wa.sent) == 1 and len(c.model.inputs) == 1
    assert set(c.model.tools) == {"update_customer"}
    event_turn = c.model.inputs[0][-1].content
    wording = (HANDOVER_NEW_RIDER if milestone.get("rider_changed") else HANDOVER_INLINE).format(code="683291")
    assert wording.strip() in event_turn and DELIVERY_CODE_FACT.format(order=ORDER, code="683291") in event_turn
    text = c.wa.sent[0]["text"]
    # The model dropped the code, so the sender appended the code line.
    assert text.startswith("Rider update.") and text.endswith(HANDOVER_INLINE.format(code="683291").strip())
    snapshot = await state(c.app)
    assert "683291" in str(snapshot["messages"]) and "683291" not in str(logs)
    assert snapshot["last_update_text"] == {}


async def test_combined_send_falls_back_to_the_fixed_wording_and_records_it():
    c = await chat()  # the model fails
    ticket = await assignment(c, result="code")
    assert finished(c, ticket) == [True] and len(c.wa.sent) == 1
    text = c.wa.sent[0]["text"]
    assert text.endswith(HANDOVER_INLINE.format(code="683291"))
    snapshot = await state(c.app)
    assert f"Already sent to the customer: {text}" in [getattr(m, "content", "") for m in snapshot["messages"]]


@pytest.mark.parametrize("claim", [None, {"result": "deferred"}])
async def test_no_claim_sends_ordinary_update_only(claim):
    c = await chat()
    ticket = await assignment(c, result=claim)
    assert finished(c, ticket) == [True] and len(c.wa.sent) == 1
    assert len([1 for name, _ in c.db.requests if name == "ordelo_wa_handover_claim"]) == 1


async def test_send_failure_is_unconfirmed_and_order_persisted():
    c = await chat(seed={"last_update_text": {ORDER: "old"}})
    c.wa.send_message = AsyncMock(side_effect=TimeoutError())
    ticket = await assignment(c, result="code")
    snapshot = await state(c.app)
    assert finished(c, ticket) == [False]
    assert snapshot["linked_orders"][ORDER]["version"] == 1
    assert snapshot["last_update_text"] == {ORDER: "old"}
    assert c.wa.send_message.await_count == 1


async def test_missing_dispatch_never_makes_unscoped_claim():
    c = await chat()
    ticket = await assignment(c, milestone={"state": "on_its_way"}, dispatch=None)
    assert finished(c, ticket) == [True]
    assert not [1 for name, _ in c.db.requests if name == "ordelo_wa_handover_claim"]


async def test_late_deferred_and_null_do_not_release(monkeypatch):
    monkeypatch.setattr("ordelo_wa_agent.progress.HANDOVER_RETRY_DELAYS", (0, 0))
    c = await chat()
    progress = c.graph.services.progress
    for result in (None, {"result": "deferred"}):
        progress.rpc = AsyncMock(return_value=result)
        progress._release = AsyncMock()
        await progress._handover("ticket", c.graph)
        assert progress.rpc.await_count == (3 if result else 1)
        progress.rpc.assert_awaited_with("ordelo_wa_handover_claim", p_ticket="ticket", p_dispatch_id=None)
        progress._release.assert_not_awaited()


async def test_frozen_terminal_regression_is_persisted_without_send():
    old = order_record(ORDER, {"state": "delivered"}, 1, "sub")
    c = await chat(seed={"linked_orders": {ORDER: old}, "retain_thread": False})
    ticket = event(c.db, c.thread, 2, update_due=True, name="preparing")
    await c.graph.services.progress.order_event(ticket, c.graph)
    snapshot = await state(c.app)
    assert finished(c, ticket) == [True] and not c.wa.sent
    assert snapshot["linked_orders"][ORDER]["milestone"] == {"state": "delivered"}
    assert snapshot["linked_orders"][ORDER]["version"] == 2 and not snapshot["retain_thread"]


@pytest.mark.parametrize("row", [None, {"order_number": ORDER, "state": "delivered"}])
async def test_entry_gate_reconciles_one_read_preserving_other_order(row):
    other = "BNAT-OTHER-13"
    orders = {n: order_record(n, {"state": "preparing"}, 3, "sub") for n in (ORDER, other)}
    c = await chat(seed={"linked_orders": orders, "retain_thread": True, "selected_order": ORDER})
    c.db.status = [row] if row else []
    assert await c.graph.in_progress_for(PHONE) == (True, other)
    calls = [args for name, args in c.db.requests if name == "ordelo_wa_status"]
    assert calls == [{"p_sender": PHONE, "p_order_number": ORDER}]
    snapshot = await state(c.app)
    assert snapshot["retain_thread"] and snapshot["linked_orders"][other]["flags"]["open"]
    if row:
        assert not snapshot["linked_orders"][ORDER]["flags"]["open"]
    else:
        assert ORDER not in snapshot["linked_orders"]


async def test_rider_mismatch_claim_refused_by_contract():
    c = await chat()
    progress = c.graph.services.progress
    original = progress.rpc

    async def rpc(name, **kwargs):
        if name == "ordelo_wa_handover_claim":
            assert kwargs["p_dispatch_id"] == "41"  # ticket is for A, live dispatch is B
            return None
        return await original(name, **kwargs)

    progress.rpc = rpc
    ticket = await assignment(c, milestone={"state": "rider_assigned", "rider": 41}, dispatch=42)
    assert finished(c, ticket) == [True] and len(c.wa.sent) == 1
    assert "delivery code" not in c.wa.sent[0]["text"]


async def test_code_send_never_suppressed_on_new_assignment():
    c = await chat()
    await assignment(c, version=1, result="code")
    await assignment(c, version=2, result="code")
    assert len(c.wa.sent) == 2 and c.wa.sent[0]["text"] == c.wa.sent[1]["text"]


async def test_late_release_uses_private_path():
    c = await chat()
    progress = c.graph.services.progress
    claim = {"kind": "handover", "code": "683291", "destination": PHONE,
             "order_number": ORDER, "chat_thread_id": c.thread, "thread_started": False}
    progress.rpc = AsyncMock(return_value=claim)
    progress._release = AsyncMock()
    await progress._handover("ticket", c.graph)
    progress._release.assert_awaited_once_with(c.graph, claim, "handover_code", claim["code"])


async def test_late_code_is_an_agent_run_and_not_a_private_detail():
    c = await chat(call("update_customer", message="Your delivery code is 683291."))
    claim = {"kind": "handover", "code": "683291", "destination": PHONE,
             "order_number": ORDER, "chat_thread_id": c.thread, "thread_started": False}
    await c.graph.services.progress._release(c.graph, claim, "handover_code", "683291")
    assert [sent["text"] for sent in c.wa.sent] == ["Your delivery code is 683291."]
    assert set(c.model.tools) == {"update_customer"} and len(c.model.inputs) == 1
    event_turn = c.model.inputs[0][-1].content
    assert HANDOVER.format(order=ORDER, code="683291") in event_turn
    assert DELIVERY_CODE_FACT.format(order=ORDER, code="683291") in event_turn
    snapshot = await state(c.app)
    assert "683291" not in str(snapshot.get("private_details") or {})


async def test_late_code_falls_back_to_the_fixed_wording_and_records_it():
    c = await chat()  # the model fails
    claim = {"kind": "handover", "code": "683291", "destination": PHONE,
             "order_number": ORDER, "chat_thread_id": c.thread, "thread_started": False}
    await c.graph.services.progress._release(c.graph, claim, "handover_code", "683291")
    text = HANDOVER.format(order=ORDER, code="683291")
    assert [sent["text"] for sent in c.wa.sent] == [text]
    snapshot = await state(c.app)
    assert f"Already sent to the customer: {text}" in [getattr(m, "content", "") for m in snapshot["messages"]]


async def test_gate_last_open_binding_is_released():
    c = await chat(seed={"linked_orders": {ORDER: order_record(ORDER, {"state": "preparing"})},
                         "retain_thread": True})
    assert await c.graph.in_progress_for(PHONE) == (False, None)
    assert not (await state(c.app))["retain_thread"]


async def test_status_action_reconciles_final_and_no_access():
    c = await chat(seed={"linked_orders": {ORDER: order_record(ORDER, {"state": "preparing"}, 4)},
                         "retain_thread": True})
    actions = c.graph.services
    context = RunContext(PHONE, c.thread)
    snapshot = await state(c.app)
    c.db.status = [{"order_number": ORDER, "state": "cancelled", "payment_state": "released"}]
    _, updates = await actions.status(context, snapshot, ORDER)
    assert not updates["retain_thread"] and updates["linked_orders"][ORDER]["milestone"]["payment"] == "released"
    c.db.status = []
    _, updates = await actions.status(context, snapshot, ORDER)
    assert not updates["retain_thread"] and ORDER not in updates["linked_orders"]
