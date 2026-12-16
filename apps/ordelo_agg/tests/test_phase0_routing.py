"""Phase 0 B4: read-only tools all run, one mutating tool per model step, every tool call id answered."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from langchain_core.messages import AIMessage, ToolMessage

from test_app import PHONE, deliver
from ordelo_wa_agent.graph import RunContext
from test_app import FakeModel, build, runner
from test_order_event_run import ReceiptDb


async def chat(*replies, discovery=None):
    model = FakeModel(*replies)
    app, wa = build(db=ReceiptDb(), model=model, discovery=discovery)
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    await graph.run(RunContext(PHONE, thread), persist_only=True, state_update_dict={"welcomed": True})
    return SimpleNamespace(app=app, wa=wa, model=model, graph=graph)


def many(*calls):
    return AIMessage(content="", tool_calls=[
        {"name": name, "args": args, "id": f"call_{i}_{name}"} for i, (name, args) in enumerate(calls)
    ])


def tool_messages(model):
    return [msg for msg in model.inputs[-1] if isinstance(msg, ToolMessage)]


async def test_order_status_with_two_other_reads_runs_all_three():
    lookup = SimpleNamespace(read=AsyncMock(return_value={"towns": []}))
    c = await chat(
        many(("order_status", {}), ("list_towns", {}), ("search_menu", {"query": "burger"})),
        AIMessage(content="", tool_calls=[{"name": "send_options", "args": {"text": "Done."}, "id": "done"}]),
        discovery=lookup,
    )
    await deliver(c.app, c.wa, "status, towns and burgers?")
    operations = [call.args[0].operation for call in lookup.read.await_args_list]
    assert sorted(operations) == ["list_towns", "search_menu"]
    answered = {msg.tool_call_id for msg in tool_messages(c.model)}
    assert answered == {"call_0_order_status", "call_1_list_towns", "call_2_search_menu"}
    assert [row["text"] for row in c.wa.sent] == ["Done."]


async def test_one_mutating_tool_per_step_and_every_call_id_answered():
    lookup = SimpleNamespace(read=AsyncMock(return_value={"towns": []}))
    c = await chat(
        many(("list_towns", {}), ("send_options", {"text": "First."}), ("send_options", {"text": "Second."})),
        AIMessage(content="", tool_calls=[{"name": "send_options", "args": {"text": "Final."}, "id": "done"}]),
        discovery=lookup,
    )
    await deliver(c.app, c.wa, "towns?")
    assert lookup.read.await_count == 1
    messages = {msg.tool_call_id: msg.content for msg in tool_messages(c.model)}
    assert set(messages) == {"call_0_list_towns", "call_1_send_options", "call_2_send_options"}
    assert "re-issue" in messages["call_1_send_options"].lower()
    assert "re-issue" in messages["call_2_send_options"].lower()
    assert [row["text"] for row in c.wa.sent] == ["Final."]  # nothing was sent before the reads finished


async def test_two_mutating_tools_without_reads_send_one_then_loop():
    c = await chat(
        many(("send_options", {"text": "First."}), ("send_menu_link", {})),
        AIMessage(content="", tool_calls=[{"name": "send_options", "args": {"text": "Second."}, "id": "again"}]),
    )
    await deliver(c.app, c.wa, "hello")
    assert [row["text"] for row in c.wa.sent][0] == "First."
    assert len(c.wa.sent) <= 2


async def test_model_that_keeps_pairing_a_read_with_a_send_still_sends_once():
    """Review M1: the deferred send runs on the next step instead of being deferred until the recursion limit."""
    pair = lambda tag: many(("order_status", {}), ("send_options", {"text": f"Reply {tag}."}))  # noqa: E731
    c = await chat(pair("one"), pair("two"), pair("three"), pair("four"))
    await deliver(c.app, c.wa, "where is my order?")
    assert [row["text"] for row in c.wa.sent] == ["Reply two."]
