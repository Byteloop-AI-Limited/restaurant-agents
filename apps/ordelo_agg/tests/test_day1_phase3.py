"""Regressions for the deferred proof and event-send review."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from ordelo_wa_agent.graph import order_record, reconcile_status
from ordelo_wa_agent.send import ThreadedSender
from test_app import PHONE
from test_conversation import ORDER, event, state
from test_order_event_run import chat, finished


@pytest.mark.parametrize("proof_before_event_claim", [False, True])
async def test_deferred_proof_and_assignment_races_release_once(monkeypatch, proof_before_event_claim):
    c = await chat()
    service = c.graph.services.progress
    ticket = event(c.db, c.thread, 1, update_due=True, name="rider_assigned")
    c.db.claims[ticket]["milestone"]["rider"] = 42
    c.db.claims[ticket]["dispatch_id"] = 42
    original = service.rpc
    event_claimed, release_event, finished_event, late_deferred = (asyncio.Event() for _ in range(4))
    marker = False
    payload = {"kind": "handover", "code": "683291", "destination": PHONE,
               "order_number": ORDER, "chat_thread_id": c.thread, "thread_started": False}

    async def rpc(name, **kwargs):
        nonlocal marker
        if name == "ordelo_wa_handover_claim":
            if kwargs["p_ticket"] == ticket:
                event_claimed.set()
                await release_event.wait()
                if proof_before_event_claim:
                    marker = True
                    return payload
                return None
            if not finished_event.is_set():
                late_deferred.set()
                return {"result": "deferred"}
            if marker:
                return None
            marker = True
            return payload
        result = await original(name, **kwargs)
        if name == "ordelo_wa_order_event_finish":
            finished_event.set()
        return result

    async def wait_for_finish(_delay):
        await finished_event.wait()

    service.rpc = rpc
    service._release = AsyncMock()
    monkeypatch.setattr("ordelo_wa_agent.progress.HANDOVER_RETRY_DELAYS", (0.01,))
    monkeypatch.setattr("ordelo_wa_agent.progress.asyncio.sleep", wait_for_finish)
    event_task = asyncio.create_task(service.order_event(ticket, c.graph))
    await asyncio.wait_for(event_claimed.wait(), 2)
    late_task = asyncio.create_task(service._handover("proof-ticket", c.graph))
    await asyncio.wait_for(late_deferred.wait(), 2)
    release_event.set()
    await asyncio.wait_for(asyncio.gather(event_task, late_task), 2)
    combined = sum("delivery code" in message.get("text", "") for message in c.wa.sent)
    assert combined + service._release.await_count == 1
    assert finished(c, ticket) == [True]
    assert service._release.await_count == (0 if proof_before_event_claim else 1)


async def test_non_due_event_claim_uses_marker_and_cannot_duplicate_combined():
    c = await chat()
    service = c.graph.services.progress
    original = service.rpc
    marker = False
    handover_calls = []
    payload = {"kind": "handover", "code": "683291", "destination": PHONE,
               "order_number": ORDER, "chat_thread_id": c.thread, "thread_started": False}

    async def rpc(name, **kwargs):
        nonlocal marker
        if name == "ordelo_wa_handover_claim":
            handover_calls.append(kwargs)
            if marker:
                return None
            marker = True
            return payload
        return await original(name, **kwargs)

    service.rpc = rpc
    service._release = AsyncMock()
    first = event(c.db, c.thread, 1, update_due=True, name="rider_assigned")
    c.db.claims[first]["milestone"]["rider"] = 42
    await service.order_event(first, c.graph)
    second = event(c.db, c.thread, 2, update_due=False, name="rider_assigned")
    c.db.claims[second]["milestone"]["rider"] = 42
    await service.order_event(second, c.graph)
    assert handover_calls == [{"p_ticket": first, "p_dispatch_id": "42"},
                              {"p_ticket": second, "p_dispatch_id": None}]
    assert len(c.wa.sent) == 1 and service._release.await_count == 0


@pytest.mark.parametrize("milestone", [{}, {"state": "awaiting_payment"}, {"state": "pending"}])
async def test_no_access_does_not_release_unpaid_or_unknown_linked_order(milestone):
    order = order_record(ORDER, milestone)
    order["flags"]["open"] = True  # legacy retained checkpoint with no paid progress yet
    c = await chat(seed={"linked_orders": {ORDER: order}, "retain_thread": True})
    result = reconcile_status(await state(c.app), ORDER, {"message": "no access"})
    assert result == {}
    if milestone.get("state") != "awaiting_payment":
        assert await c.graph.in_progress_for(PHONE) == (True, ORDER)
        assert (await state(c.app))["linked_orders"][ORDER] == order


async def test_failed_code_send_preserves_last_update_for_future_deduplication():
    client = AsyncMock()
    client.send_message.side_effect = TimeoutError()
    state_before = {"last_update_text": {ORDER: "same"}}
    sender = ThreadedSender(client, state_before, event=True, order_number=ORDER, code_message=True)
    with pytest.raises(TimeoutError):
        await sender.send_message(to=PHONE, text="private message")
    assert sender.last_update_text == {ORDER: "same"} and not sender.update_changed
    later = ThreadedSender(client, {"last_update_text": sender.last_update_text}, event=True, order_number=ORDER)
    await later.send_message(to=PHONE, text="same")
    assert client.send_message.await_count == 1 and later.returned


async def test_ack_history_failure_occurs_after_event_checkpoint():
    c = await chat()
    service = c.graph.services.progress
    original_run = c.graph.run

    async def fail_after_ack(context, **kwargs):
        message = kwargs.get("message")
        if message and "rider has seen" in str(message.content):
            raise RuntimeError("checkpoint failed after provider success")
        return await original_run(context, **kwargs)

    c.graph.run = fail_after_ack
    ticket = event(c.db, c.thread, 5, update_due=True)
    c.db.claims[ticket]["events"] = [{"event_key": "rider_instructions_acknowledged:1"}]
    with pytest.raises(RuntimeError):
        await service.order_event(ticket, c.graph)
    snapshot = await state(c.app)
    assert snapshot["linked_orders"][ORDER]["version"] == 5
    assert finished(c, ticket) == [False] and len(c.wa.sent) == 1
