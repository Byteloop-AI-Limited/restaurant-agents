"""Overwatch /reset and /debug: handled before thread allocation, never sent to the graph or recorded."""

import pytest
from langchain_core.messages import HumanMessage

from ordelo_wa_agent.operator_commands import NO_THREAD, RESET_DONE, RESET_REFUSED, command, debug_text

from test_app import BASE, PHONE, FakeConfigDb, FakeModel, build, call, deliver, runner

OPERATOR_ROWS = {"RESTAURANT_MENU_APP_URL": BASE + "/", "overwatch_list": f"+{PHONE}, 447700900555"}


def operator_db():
    return FakeConfigDb(dict(OPERATOR_ROWS))


async def greeted(db, *replies):
    model = FakeModel(call("send_welcome_message"), *replies)
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "Hi")
    return app, wa, model


@pytest.mark.parametrize("text", ["/reset", "/Reset", " /RESET "])
async def test_overwatch_reset_closes_the_thread_and_replies(text):
    app, wa, model = await greeted(operator_db())
    graph = runner(app)
    old = await graph.threads.current(PHONE)
    calls = len(model.inputs)
    await deliver(app, wa, text, mid="w2")
    assert wa.sent[-1] == {"to": PHONE, "text": RESET_DONE}
    assert await graph.threads.current(PHONE) is None and len(model.inputs) == calls
    assert not any(msg.content.strip().lower() == "/reset" for msg in (await graph.snapshot(old))["messages"])


async def test_overwatch_reset_without_a_thread_replies_and_allocates_nothing():
    app, wa = build(db=operator_db(), model=FakeModel())
    await deliver(app, wa, "/reset")
    assert wa.sent == [{"to": PHONE, "text": RESET_DONE}]
    assert await runner(app).threads.current(PHONE) is None


async def test_next_message_after_reset_allocates_a_fresh_thread():
    app, wa, _ = await greeted(operator_db(), call("send_welcome_message"))
    graph = runner(app)
    old = await graph.threads.current(PHONE)
    await deliver(app, wa, "/reset", mid="w2")
    await deliver(app, wa, "Hello again", mid="w3")
    new = await graph.threads.current(PHONE)
    assert new and new != old


async def test_overwatch_debug_reports_state_without_message_bodies():
    app, wa, model = await greeted(operator_db())
    graph = runner(app)
    thread_id = await graph.threads.current(PHONE)
    secret = "x" * 200
    compiled, config = await graph.session(thread_id)
    await compiled.aupdate_state(config, {
        "messages": [HumanMessage(content=secret, id="m-secret")], "retain_thread": True,
        "order_pages": {"BNAT-ABCD-12": "https://o.example/p"},
    }, as_node="record")
    calls = len(model.inputs)
    await deliver(app, wa, "/debug", mid="w2")
    text = wa.sent[-1]["text"]
    assert text.startswith("*Debug State*\n") and f"thread_id: {thread_id}" in text
    assert "retain_thread: True" in text
    assert "order_pages: {'BNAT-ABCD-12': 'https://o.example/p'}" in text and "welcomed: True" in text
    assert "messages: " in text and secret not in text and "x" * 80 + "…" in text
    assert len(model.inputs) == calls
    assert not any(msg.content == "/debug" for msg in (await graph.snapshot(thread_id))["messages"])


async def test_overwatch_debug_without_a_thread():
    app, wa = build(db=operator_db(), model=FakeModel())
    await deliver(app, wa, "/debug")
    assert wa.sent == [{"to": PHONE, "text": NO_THREAD}]
    assert await runner(app).threads.current(PHONE) is None


@pytest.mark.parametrize("rows", [None, {"RESTAURANT_MENU_APP_URL": BASE + "/", "overwatch_list": "447700900555"}])
async def test_non_overwatch_reset_refused_and_debug_silent(rows):
    db = FakeConfigDb(rows)  # None: no overwatch_list row at all, which fails closed
    app, wa = build(db=db, model=FakeModel())
    await deliver(app, wa, "/reset")
    await deliver(app, wa, "/debug", mid="w2")
    assert wa.sent == [{"to": PHONE, "text": RESET_REFUSED}]
    assert await runner(app).threads.current(PHONE) is None


async def test_non_overwatch_commands_keep_an_existing_thread_untouched():
    app, wa, model = await greeted(FakeConfigDb())
    graph = runner(app)
    thread_id = await graph.threads.current(PHONE)
    before = len((await graph.snapshot(thread_id))["messages"])
    await deliver(app, wa, "/reset", mid="w2")
    await deliver(app, wa, "/debug", mid="w3")
    assert await graph.threads.current(PHONE) == thread_id
    assert len((await graph.snapshot(thread_id))["messages"]) == before and len(model.inputs) == 1
    assert wa.sent[-1] == {"to": PHONE, "text": RESET_REFUSED}


async def test_command_inside_a_sentence_goes_to_the_graph():
    app, wa, model = await greeted(operator_db(), call("send_welcome_message"))
    graph = runner(app)
    thread_id = await graph.threads.current(PHONE)
    await deliver(app, wa, "please /reset", mid="w2")
    assert await graph.threads.current(PHONE) == thread_id and len(model.inputs) == 2
    assert any(msg.content == "please /reset" for msg in (await graph.snapshot(thread_id))["messages"])


def test_command_matching_and_debug_limits():
    assert command("/DEBUG") == "/debug" and command("/reset now") is None and command(None) is None
    assert debug_text(None, None) == NO_THREAD
    state = {"messages": [HumanMessage(content="y" * 500)] * 5, "linked_orders": {
        "BNAT-ABCD-12": {"order_number": "BNAT-ABCD-12", "milestone": {"state": "preparing"}, "version": 3,
                         "subscription_id": None, "flags": {"collection": True}}},
             "saved_details": {str(i): "z" * 100 for i in range(200)}}
    text = debug_text("ORDELO_WA-t", state)
    assert len(text) <= 4096 and "messages: 5" in text and text.count("HumanMessage: ") == 3
    assert "linked_orders: BNAT-ABCD-12 preparing collection v3" in text
