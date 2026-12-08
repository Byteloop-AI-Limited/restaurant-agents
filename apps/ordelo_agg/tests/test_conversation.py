"""Exercise the real peer graph with scripted models, fake claim RPCs and offline WhatsApp."""

import asyncio
import hashlib
import time
import warnings
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from ordelo_wa_agent import messages
from ordelo_wa_agent.graph import RunContext, display_name
from ordelo_wa_agent.progress import STOP_ALL

from test_app import PHONE, FakeConfigDb, FakeModel, build, call, deliver, runner

ORDER = "BNAT-ABCD-12"
OTHER = "447700900999"


class ClaimDb(FakeConfigDb):
    def __init__(self):
        super().__init__()
        self.claims = {}
        self.finished = []
        self.requests = []
        self.status = []
        self.details = {}
        self.entry_result = True

    def rpc(self, name, args):
        self.requests.append((name, args))
        ticket = args.get("p_ticket")
        if name == "ordelo_wa_order_event_claim":
            result = self.claims.pop(ticket, {"result": "missing"})
        elif name == "ordelo_wa_order_event_finish":
            self.finished.append(args)
            result = None
        elif name == "ordelo_wa_status":
            ref = args["p_order_number"]
            result = [row for row in self.status if not ref or row["order_number"] == ref]
        elif name in {"ordelo_wa_rich_claim", "ordelo_wa_handover_claim", "ordelo_wa_private_link_claim"}:
            result = self.details.get((name, ticket))
        else:
            return super().rpc(name, args)
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=result))


async def state(app, sender=PHONE):
    graph = runner(app)
    return await graph.snapshot(await graph.threads.current(sender))


def event(db, thread_id, version, *, sender=PHONE, update_due=False, name="preparing", started=False, order_number=ORDER):
    ticket = str(uuid4())
    db.claims[ticket] = {
        "result": "claimed", "ticket": ticket, "subscription_id": str(uuid4()),
        "order_number": order_number, "chat_thread_id": thread_id, "thread_started": started, "version": version,
        "milestone": {"state": name}, "destination": sender, "update_due": update_due,
        "events": [{"id": 1, "event_key": "restaurant_accepted", "created_at": "2026-12-07T20:00:00Z"}],
    }
    return ticket


def wake(app, ticket):
    with TestClient(app) as client:
        assert client.post("/order-event-wake", headers={"X-Ordelo-Event": ticket}).status_code == 204


async def test_named_first_message_answers_question_without_resolving_shopping_location():
    lookup = SimpleNamespace(read=AsyncMock(return_value={"towns": [{"display_name": "Bromley"}]}))
    model = FakeModel(call("list_towns"), call("send_welcome_message", answer="Yes, we cover Bromley."))
    db = ClaimDb()
    app, wa = build(db=db, model=model, discovery=lookup)
    await deliver(app, wa, "Do you cover Bromley?")
    await deliver(app, wa, "Do you cover Bromley?")
    sent, = wa.sent
    assert sent["text"] == ("Hi, Priya! Tap Open menu.\nLinked orders get updates here. Reply STOP to opt out."
                            "\n\nYes, we cover Bromley.")
    assert [button.title for button in sent["buttons"]] == ["Open menu"]
    assert not [name for name, _ in db.requests if name.startswith(("ordelo_wa_entry", "ordelo_wa_profile"))]
    observed = await state(app)
    assert any(isinstance(msg, HumanMessage) and msg.content == "Do you cover Bromley?" for msg in observed["messages"])
    assert any(msg.content == "Call tool send_welcome_message" for msg in observed["messages"])
    assert observed["wa_name"] == "Priya" and observed["welcomed"]
    assert any(isinstance(msg, ToolMessage) and "Bromley" in msg.content for msg in model.inputs[1])


async def test_hours_tool_feeds_model_for_follow_up():
    discovery = SimpleNamespace(read=AsyncMock(return_value={"open_at": "17:30"}))
    model = FakeModel(call("send_welcome_message"), call("opening_hours", restaurant="BNAT", local_date="2026-12-08"),
                      call("send_options", text="BNAT opens at 5:30 pm tomorrow.", options=["Open menu"]))
    app, wa = build(model=model, discovery=discovery)
    await deliver(app, wa, "Hi")
    await deliver(app, wa, "What time does BNAT open tomorrow?", mid="w2")
    assert discovery.read.await_args.args[0].operation == "opening_hours"
    assert discovery.read.await_args.args[0].rest_ref == "BNAT"
    assert discovery.read.await_args.args[0].local_date.isoformat() == "2026-12-08"
    assert any(isinstance(msg, ToolMessage) and "17:30" in msg.content for msg in model.inputs[-1])
    assert wa.sent[-1]["text"] == "BNAT opens at 5:30 pm tomorrow."


async def test_order_event_without_send_is_seen_by_next_turn():
    model = FakeModel(call("send_welcome_message"), call("send_options", text="It's preparing.", options=["Check status"]))
    db = ClaimDb()
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "Hi")
    ticket = event(db, await runner(app).threads.current(PHONE), 1)
    wake(app, ticket)
    assert len(wa.sent) == 1 and len(model.inputs) == 1
    assert (await state(app))["retain_thread"]
    assert db.finished == [{"p_ticket": ticket, "p_accepted": True}]
    await deliver(app, wa, "Any news?", mid="w2")
    assert any(isinstance(msg, SystemMessage) and "restaurant_accepted" in msg.content for msg in model.inputs[-1])


@pytest.mark.parametrize("terminal, update_text", [
    ("delivered", "Your order was delivered."),
    ("collected", "Your order was collected."),
    ("cancelled", "Your order was cancelled."),
])
async def test_duplicate_and_older_versions_do_not_send_or_change_retention(terminal, update_text):
    db = ClaimDb()
    app, wa = build(db=db, model=FakeModel(call("send_welcome_message"), call("send_welcome_message")))
    await deliver(app, wa, "Hi")
    await deliver(app, wa, "Hi", mid="other", sender=OTHER)
    tid = await runner(app).threads.current(PHONE)
    latest = event(db, tid, 7, update_due=True, name=terminal)
    wake(app, latest)
    for version in [7, 6]:
        wake(app, event(db, tid, version, update_due=True))
    wake(app, latest)
    snapshot = await state(app)
    assert snapshot["linked_orders"][ORDER]["version"] == 7 and not snapshot["retain_thread"]
    assert not (await state(app, OTHER)).get("linked_orders")
    assert len(wa.sent) == 3 and wa.sent[-1]["text"] == update_text
    assert [request["p_accepted"] for request in db.finished] == [True, False, False]


async def test_model_outage_stop_waits_for_yes_and_events_still_run():
    db = ClaimDb()
    app, wa = build(db=db, model=FakeModel(RuntimeError("offline")))
    await deliver(app, wa, "STOP")
    card, = wa.sent
    assert [button.title for button in card["buttons"]] == ["Yes", "No"]
    assert not hasattr(db, "stops")
    before = await state(app)
    assert any(isinstance(msg, HumanMessage) and msg.content == "STOP" for msg in before["messages"])
    wake(app, event(db, await runner(app).threads.current(PHONE), 1, update_due=True))
    assert (await state(app))["retain_thread"]
    assert "Yes or No" in wa.sent[-1]["text"]
    yes = card["buttons"][0].callback_data
    inbound = app.state.ordelo_wa_runtime.inbound
    update = SimpleNamespace(id="tap", from_user=SimpleNamespace(wa_id=PHONE), data=yes,
                             reply_to_message=SimpleNamespace(message_id="wamid.sent1"))
    await inbound.callback(wa, update)
    assert db.stops == ["ordelo_wa_dual_stop"] and wa.sent[-1]["text"] == STOP_ALL
    await inbound.callback(wa, update)
    assert db.stops == ["ordelo_wa_dual_stop"]


async def test_no_deterministic_welcome_in_model_outage():
    app, wa = build(model=FakeModel(RuntimeError("offline")))
    await deliver(app, wa, "Hello")
    assert wa.sent == []
    assert any(msg.content == "Hello" for msg in (await state(app))["messages"])


async def test_postcode_stays_out_of_tool_schema_and_model_input():
    discovery = SimpleNamespace(read=AsyncMock(return_value={"status": "deliverable"}))
    model = FakeModel(call("order_eligibility", mode="delivery", restaurant="BNAT"),
                      call("send_welcome_message", answer="Delivery is available."))
    app, wa = build(model=model, discovery=discovery)
    await deliver(app, wa, "Can you deliver to SP1 1AA?")
    assert discovery.read.await_args.kwargs == {"postcode": "SP1 1AA"}
    assert "SP1 1AA" not in str(model.inputs)
    assert "postcode" not in model.tools["order_eligibility"].tool_call_schema.model_fields
    assert any("SP1 1AA" in msg.content for msg in (await state(app))["messages"])


async def test_return_token_is_only_handed_to_its_tool():
    model = FakeModel()  # a token turn ends in redeem: the model is never called
    app, wa = build(model=model)
    service = runner(app).services
    service.profile_return = SimpleNamespace(claim=AsyncMock(return_value="009031"))
    token = "J" * 43
    await deliver(app, wa, f"Review my Ordelo saved delivery details ORDELO-RETURN-{token}")
    service.profile_return.claim.assert_awaited_once_with(PHONE, token)
    snapshot = await state(app)
    assert "saved_details" not in snapshot  # one-use codes never enter graph state (ADR-0029 decision 6)
    assert token not in str(snapshot["messages"]) + str(model.inputs)
    assert model.inputs == []
    sent, = wa.sent  # exactly one plain message: no Open menu, no finder
    assert sent == {"to": PHONE, "text": "Your Ordelo saved delivery details code is 009031. Enter it on the Ordelo page."}
    assert "009031" not in str(snapshot)
    assert snapshot["welcomed"]


@pytest.mark.parametrize("thread_started, milestone", [(False, "preparing"), (True, "preparing"), (True, "delivered")])
async def test_details_wake_persists_to_resolved_chat_without_model(thread_started, milestone):
    db = ClaimDb()
    app, wa = build(db=db)
    thread = (await runner(app).threads.allocate(PHONE, touch=True))["thread_id"]
    ticket = str(uuid4())
    claim = {"kind": "code", "chat_thread_id": thread, "destination": PHONE,
             "order_number": ORDER, "thread_started": thread_started}
    if thread_started:
        claim["milestone"] = {"state": milestone}
    db.details["ordelo_wa_rich_claim", ticket] = claim
    with TestClient(app) as client:
        assert client.post("/details-wake", headers={"X-Ordelo-Details": ticket}).status_code == 204
    snapshot = await state(app)
    code = snapshot["private_details"][ORDER]["check_code"]
    assert code in wa.sent[0]["text"] and len(code) == 6
    if thread_started:
        seed, = snapshot["messages"]
        assert isinstance(seed, SystemMessage) and f"started from an update on order {ORDER}" in seed.content
        assert snapshot["welcomed"] is True and "wa_name" not in snapshot
        assert snapshot["retain_thread"] is (milestone == "preparing")
    else:
        assert not snapshot.get("messages")
    assert len(wa.sent) == 1
    assert hashlib.sha256(code.encode()).hexdigest() == db.requests[-1][1]["p_code_hash"]


@pytest.mark.parametrize("ask", [True, False])
async def test_stale_peer_route_invokes_lifecycle_tool(ask):
    name = "capture_marketing_consent" if ask else "terminate_conversation"
    args = {} if ask else {"reason": "Inactivity"}
    app, wa = build(model=FakeModel(call(name, **args)))
    graph = runner(app)
    graph.threads.due = ask
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    await graph.run(RunContext(PHONE, thread), persist_only=True, message=HumanMessage(content="Hi"))
    body = {"job_run_id": str(uuid4()), "threads": [{"thread_id": thread, "recipient": PHONE},
                                                   {"thread_id": "SFCS-1", "recipient": PHONE}]}
    with TestClient(app) as client:
        assert client.post("/thread-hooks/SFCS/terminate-stale-active-threads", json=body).status_code == 404
        response = client.post("/thread-hooks/ORDELO_WA/terminate-stale-active-threads", json=body)
        assert response.status_code == 202
        assert response.json() == {"job_run_id": body["job_run_id"], "received_count": 2, "queued_count": 1}
        assert client.post("/conversation-idle-wake", json=body).status_code == 404
        assert client.post("/progress-wake").status_code == 404
    assert (await graph.threads.current(PHONE) == thread) is ask
    assert len(wa.sent) == 1
    if not ask:
        assert wa.sent[0]["text"] == messages.INACTIVITY_CLOSED


async def test_first_reply_without_welcome_call_still_sends_the_named_welcome():
    model = FakeModel(call("send_options", text="Yes, we cover Bromley.", options=["Open menu"]))
    app, wa = build(model=model)
    await deliver(app, wa, "Do you cover Bromley?")
    sent, = wa.sent
    assert sent["text"].startswith("Hi, Priya! Tap Open menu.") and "Yes, we cover Bromley." in sent["text"]
    assert (await state(app))["welcomed"]


async def test_welcomed_chat_never_gets_a_second_welcome():
    model = FakeModel(call("send_welcome_message"), call("send_welcome_message", answer="again"))
    app, wa = build(model=model)
    await deliver(app, wa, "Hi")
    await deliver(app, wa, "Hi again", mid="w2")
    assert len(wa.sent) == 1


async def test_stale_consent_failure_makes_one_attempt():
    model = FakeModel(call("capture_marketing_consent"), call("capture_marketing_consent"))
    app, wa = build(model=model)
    graph = runner(app)
    graph.threads.due = True
    graph.threads.consent_issue = AsyncMock(return_value={"result": "no_thread"})
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    await graph.run(RunContext(PHONE, thread), persist_only=True, message=HumanMessage(content="Hi"))
    await graph.stale_turn(thread, PHONE, "stale")
    assert len(model.inputs) == 1 and graph.threads.consent_issue.await_count == 1
    assert "capture_marketing_consent" in model.inputs[0][-1].content  # the consent instruction, not terminate


async def test_unanswered_stop_card_keeps_the_thread_open_when_stale():
    app, wa = build(model=FakeModel(RuntimeError("offline"), call("terminate_conversation", reason="idle")))
    await deliver(app, wa, "STOP")
    graph = runner(app)
    thread = await graph.threads.current(PHONE)
    await graph.stale_turn(thread, PHONE, "stale")
    assert await graph.threads.current(PHONE) == thread and len(wa.sent) == 1


async def test_failed_full_stop_retry_button_keeps_the_full_scope():
    class FailingStop(ClaimDb):
        def rpc(self, name, args):
            if name == "ordelo_wa_dual_stop":
                return SimpleNamespace(execute=lambda: SimpleNamespace(data={"result": "unavailable"}))
            return super().rpc(name, args)

    app, wa = build(db=FailingStop(), model=FakeModel(RuntimeError("offline")))
    await deliver(app, wa, "STOP")
    update = SimpleNamespace(id="tap", from_user=SimpleNamespace(wa_id=PHONE), data=wa.sent[0]["buttons"][0].callback_data,
                             reply_to_message=SimpleNamespace(message_id="wamid.sent1"))
    await app.state.ordelo_wa_runtime.inbound.callback(wa, update)
    assert [button.title for button in wa.sent[-1]["buttons"]] == ["STOP"]


class SlowClaimDb(ClaimDb):
    """The first ticket's claim is slow, so without the A7 lock the later version would reach the chat first."""

    def __init__(self):
        super().__init__()
        self.slow = set()

    def rpc(self, name, args):
        if name == "ordelo_wa_order_event_claim" and args.get("p_ticket") in self.slow:
            time.sleep(0.2)
        return super().rpc(name, args)


async def test_concurrent_wakes_are_processed_in_claim_order():
    db = SlowClaimDb()
    app, wa = build(db=db, model=FakeModel(call("send_welcome_message")))
    await deliver(app, wa, "Hi")
    graph = runner(app)
    tid = await graph.threads.current(PHONE)
    v1 = event(db, tid, 1, update_due=True, name="accepted")
    v2 = event(db, tid, 2, update_due=True, name="preparing")
    db.slow.add(v1)
    progress = graph.services.progress
    await asyncio.gather(progress.order_event(v1, graph), progress.order_event(v2, graph))
    claims = [args["p_ticket"] for name, args in db.requests if name == "ordelo_wa_order_event_claim"]
    assert claims == [v1, v2]
    assert db.finished == [{"p_ticket": v1, "p_accepted": True}, {"p_ticket": v2, "p_accepted": True}]
    assert [sent["text"] for sent in wa.sent[1:]] == [
        "The restaurant has accepted your order. We're assigning a rider and will keep you updated.", "The restaurant is preparing your food.",
    ]
    assert (await state(app))["linked_orders"][ORDER]["version"] == 2


async def test_order_event_starts_a_thread_without_a_welcome():
    db = ClaimDb()
    model = FakeModel(call("send_options", text="It's preparing.", options=["Check status"]))
    app, wa = build(db=db, model=model)
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=False))["thread_id"]
    wake(app, event(db, thread, 1, update_due=True, started=True))
    snapshot = await state(app)
    assert snapshot["welcomed"] is True and snapshot["retain_thread"] is True
    assert "wa_name" not in snapshot
    assert any(isinstance(seed, SystemMessage) and f"started from an update on order {ORDER}" in seed.content
               for seed in snapshot["messages"])
    assert len(wa.sent) == 1 and len(model.inputs) == 1
    model.responses = iter([call("send_options", text="It's preparing.", options=["Check status"])])
    await deliver(app, wa, "Any news?")
    assert len(wa.sent) == 2 and wa.sent[-1]["text"] == "It's preparing."


async def test_idle_thread_stays_open_until_all_linked_orders_are_terminal():
    db = ClaimDb()
    model = FakeModel(call("terminate_conversation", reason="Inactivity"))
    app, wa = build(db=db, model=model)
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=False))["thread_id"]
    other_order = "STRK-ABCD-25"
    wake(app, event(db, thread, 1, started=True))
    wake(app, event(db, thread, 1, order_number=other_order))
    wake(app, event(db, thread, 2, name="collected"))
    await graph.stale_turn(thread, PHONE, "The chat is stale.")
    assert (await graph.snapshot(thread))["retain_thread"] is True
    assert await graph.threads.current(PHONE) == thread
    assert not model.inputs and not wa.sent

    wake(app, event(db, thread, 2, order_number=other_order, name="cancelled"))
    assert (await graph.snapshot(thread))["retain_thread"] is False
    await graph.stale_turn(thread, PHONE, "The chat is stale.")
    assert await graph.threads.current(PHONE) is None
    assert len(model.inputs) == 1 and not wa.sent


async def test_stale_route_honors_checkpoint_retention_but_closes_silently_at_idle_cap():
    model = FakeModel()
    app, wa = build(model=model)
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    await graph.run(RunContext(PHONE, thread), persist_only=True, message=HumanMessage(content="Hi"),
                    state_update_dict={"retain_thread": True})
    await graph.stale_turn(thread, PHONE, "The chat is stale.")
    assert await graph.threads.current(PHONE) == thread
    graph.threads.stale = AsyncMock(return_value="idle_cap")
    graph.threads.consent_due = AsyncMock(return_value=True)
    await graph.stale_turn(thread, PHONE, "The chat is stale.")
    assert await graph.threads.current(PHONE) is None
    graph.threads.consent_due.assert_not_called()
    assert not model.inputs and not wa.sent


@pytest.mark.parametrize("had_customer_turn, send_failed", [(False, False), (True, False), (True, True)])
async def test_normal_close_notifies_only_customer_threads(had_customer_turn, send_failed):
    model = FakeModel(call("terminate_conversation", reason="Inactivity"))
    app, wa = build(model=model)
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    message = HumanMessage(content="Hi") if had_customer_turn else SystemMessage(content="Order update")
    await graph.run(RunContext(PHONE, thread), persist_only=True, message=message)
    if send_failed:
        wa.send_message = AsyncMock(side_effect=RuntimeError("WhatsApp unavailable"))
    await graph.stale_turn(thread, PHONE, "The chat is stale.")
    assert await graph.threads.current(PHONE) is None
    if send_failed:
        wa.send_message.assert_awaited_once_with(to=PHONE, text=messages.INACTIVITY_CLOSED)
    else:
        assert [sent["text"] for sent in wa.sent] == ([messages.INACTIVITY_CLOSED] if had_customer_turn else [])


@pytest.mark.parametrize("raw,usable", [
    ("l0rna", "l0rna"), ("Sam 2", "Sam 2"), ("Ali 07700900123", None), ("Room 101", None), ("www.x", None), ("", None),
])
def test_display_name_allows_digits_but_not_phone_like_runs(raw, usable):
    assert display_name(raw) == usable


def test_run_context_repr_masks_customer_identifiers():
    context = RunContext(PHONE, "ORDELO_WA-" + str(uuid4()), postcode="SP1 1AA", token="T" * 43)
    text = repr(context)
    assert PHONE not in text and "SP1" not in text and "T" * 43 not in text
    assert not any(run in text for run in [PHONE[i:i + 4] for i in range(len(PHONE) - 3)])


async def test_tool_turn_emits_no_serializer_warning():
    discovery = SimpleNamespace(read=AsyncMock(return_value={"open_at": "17:30"}))
    model = FakeModel(call("opening_hours", restaurant="Burger Nation", local_date="2026-12-08"),
                      call("send_welcome_message", answer="BNAT opens at 5:30 pm."))
    app, wa = build(model=model, discovery=discovery)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        await deliver(app, wa, "What time does Burger Nation open tomorrow?")
    assert discovery.read.await_count == 1 and wa.sent
    assert not [w for w in caught if "Serializ" in str(w.message) or PHONE in str(w.message)]


def test_lookup_tools_need_no_town_for_a_known_restaurant():
    model = FakeModel()
    build(model=model)
    for name in ("opening_hours", "search_menu"):
        fields = model.tools[name].tool_call_schema.model_fields
        assert "runtime" not in fields and not fields["town"].is_required() and "restaurant" in fields
