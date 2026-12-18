"""Phase 0 S9 part 1: a failed customer turn sends one honest fallback, never raises, never double-sends."""

from types import SimpleNamespace

from ordelo_wa_agent.runner import TURN_FAILED
from ordelo_wa_agent.send import ThreadedSender
from test_app import PHONE, FakeModel, build, deliver, runner
from test_order_event_run import ReceiptDb


def boom(self, *_args, **_kwargs):
    raise RuntimeError("checkpoint database down")


async def setup(monkeypatch, run):
    app, wa = build(db=ReceiptDb(), model=FakeModel())
    graph = runner(app)
    monkeypatch.setattr(type(graph), "run", run)
    return app, wa, graph


async def test_failed_turn_sends_one_short_fallback_and_logs(monkeypatch):
    from loguru import logger

    logs = []
    sink = logger.add(logs.append, level="WARNING")
    async def run(self, context, **_kwargs):
        raise RuntimeError("checkpoint database down")

    app, wa, _ = await setup(monkeypatch, run)
    await deliver(app, wa, "Where is my order?")  # must not raise
    assert wa.sent == [{"to": PHONE, "text": TURN_FAILED}]
    logger.remove(sink)
    assert any("customer turn failed" in str(line) for line in logs)
    assert "checkpoint" not in TURN_FAILED and len(TURN_FAILED) < 100


async def test_no_fallback_when_the_turn_already_sent_something(monkeypatch):
    async def run(self, context, **_kwargs):
        context.wa_client = ThreadedSender(self.services.wa, {})
        await context.wa_client.send_message(to=context.sender, text="Partial answer.")
        raise RuntimeError("late failure")

    app, wa, _ = await setup(monkeypatch, run)
    await deliver(app, wa, "hello")
    assert [row["text"] for row in wa.sent] == ["Partial answer."]


async def test_no_fallback_after_an_ambiguous_send_attempt(monkeypatch):
    async def run(self, context, **_kwargs):
        context.wa_client = ThreadedSender(SimpleNamespace(send_message=boom), {})
        await context.wa_client.send_message(to=context.sender, text="maybe delivered")

    app, wa, _ = await setup(monkeypatch, run)
    await deliver(app, wa, "hello")
    assert wa.sent == []


async def test_a_failing_fallback_never_raises(monkeypatch):
    async def run(self, context, **_kwargs):
        raise RuntimeError("down")

    app, wa, _ = await setup(monkeypatch, run)

    async def refuse(**_kwargs):
        raise RuntimeError("WhatsApp down")

    monkeypatch.setattr(wa, "send_message", refuse)
    await deliver(app, wa, "hello")  # no exception


async def test_successful_turn_sends_no_fallback():
    from langchain_core.messages import AIMessage

    app, wa = build(db=ReceiptDb(), model=FakeModel(AIMessage(content="", tool_calls=[
        {"name": "send_welcome_message", "args": {}, "id": "w"}])))
    await deliver(app, wa, "hi")
    assert all(row["text"] != TURN_FAILED for row in wa.sent) and len(wa.sent) == 2
