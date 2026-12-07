"""S1 model follow-ups: a scripted fake chat model inside the real compiled response graph.

Covers routing (status stays deterministic; generic shopping questions reach the model), the privacy gate, output
screening, quota/in-flight/deadline/provider failures (each gives exactly one fixed card) and, on a local throwaway
Postgres, durable context across a fresh app, no connection held during inference and stale-snapshot rejection.
"""

import asyncio

import pytest
from langchain_core.messages import AIMessage

from ordelo_wa_agent import messages
from ordelo_wa_agent.agent import Responder
from ordelo_wa_agent.app import create_ordelo_wa_app
from ordelo_wa_agent.conversation import ConversationStore
from ordelo_wa_agent.intent import classify
from ordelo_wa_agent.privacy import screen_answer, screen_question

from test_app import BASE, PHONE, FakeConfigDb, FakeWa, card, deliver, make_settings, values
from test_conversation import _provider, _state, db_only, pool  # noqa: F401  (fixture)


class ScriptedModel:
    """Returns scripted answers in order and records every message list it was given."""

    def __init__(self, *answers, delay=0.0, error=None):
        self.answers, self.inputs, self.delay, self.error = list(answers), [], delay, error

    async def ainvoke(self, msgs, config=None):
        self.inputs.append([(type(m).__name__, m.content) for m in msgs])
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return AIMessage(self.answers.pop(0))


class MemoryStore:
    """ConversationStore stand-in for routing tests: keeps turns per chat in memory."""

    def __init__(self):
        self.turns, self.menus = {}, []

    async def record_menu(self, sender):
        self.menus.append(sender)
        self.turns.setdefault(sender, []).append({"role": "event", "kind": "menu"})

    async def followup(self, sender, question, respond):
        answer = await respond(list(self.turns.get(sender, [])))
        if answer is not None:
            self.turns.setdefault(sender, []).extend([{"role": "user", "text": question},
                                                       {"role": "assistant", "text": answer}])
        return answer


def build(model=None, store=None, responder=None, db=None):
    holder = {}

    def wa_factory(settings, app):
        holder["wa"] = FakeWa("inbox")
        return holder["wa"]

    resp = responder if responder is not None else (Responder(model) if model is not None else None)
    app = create_ordelo_wa_app(settings_loader=lambda: make_settings(values(1001), db), wa_factory=wa_factory,
                               conversation_factory=lambda s: store, responder_factory=lambda s: resp)
    return app, holder["wa"]


# --- routing and screens ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("text,kind", [
    ("Can I collect instead?", "followup"), ("Do I need a postcode for that?", "followup"),
    ("where can I order?", "followup"), ("Any vegan places in Salisbury?", "followup"),
    ("where is my order?", "status"), ("is it ready?", "status"), ("track my order", "status"),
    ("Hi, menu please.", "shopping"), ("Can you start it with BR6 0AB?", "shopping"), ("Menu in Salisbury", "shopping"),
    ("what time is it", "other"), ("ORDELO-INV-clipped", "other"),
])
def test_classification(text, kind):
    assert classify(text, ("salisbury",)).kind == kind


@pytest.mark.parametrize("text", ["Can I collect from 12 High St?", "Can I order? call me 07700900123",
                                  "is www.x.com food good?", "order for bob@example.com?", "ORDELO-ME-x order?",
                                  "What is the weather?", "x" * 301])
def test_privacy_gate_rejects(text):
    assert screen_question(text) is None


@pytest.mark.parametrize("answer", ["Delivery costs £2.", "Open until 10pm.", "See https://x.app", "Send me your address.",
                                    "Please share your phone number.", "", "y" * 351, None])
def test_output_screen_rejects(answer):
    assert screen_answer(answer) is None


def test_output_screen_accepts_plain_guidance():
    assert screen_answer(" Yes, you can  collect.\nChoose your town. ") == "Yes, you can collect. Choose your town."


# --- inbound with a scripted model --------------------------------------------------------------------------------

async def test_followup_answer_goes_on_the_card_with_the_link():
    model = ScriptedModel("Yes. Choose your town and pick a restaurant offering collection.")
    store = MemoryStore()
    app, wa = build(model, store)
    await deliver(app, wa, "hi", mid="m1")
    await deliver(app, wa, "Can I collect instead?", mid="m2")
    assert wa.sent == [card(f"{BASE}/town?via=wa"),
                       card(f"{BASE}/town?via=wa", "Yes. Choose your town and pick a restaurant offering collection.")]
    (inputs,) = model.inputs
    assert inputs[0][0] == "SystemMessage" and inputs[-1] == ("HumanMessage", "Can I collect instead?")
    assert ("AIMessage", "(Sent the Ordelo menu card with the Open menu button.)") in inputs
    assert all(PHONE not in content for _, content in inputs)


async def test_context_carries_to_the_next_question():
    model = ScriptedModel("Yes, collection works. Choose your town.", "No, collection never needs a postcode.")
    store = MemoryStore()
    app, wa = build(model, store)
    await deliver(app, wa, "Can I collect instead?", mid="m1")
    await deliver(app, wa, "Do I need a postcode for that?", mid="m2")
    assert ("HumanMessage", "Can I collect instead?") in model.inputs[1]
    assert ("AIMessage", "Yes, collection works. Choose your town.") in model.inputs[1]
    assert wa.sent[1]["text"] == "No, collection never needs a postcode." and len(wa.sent) == 2


async def test_named_town_in_a_question_uses_that_town_link():
    model = ScriptedModel("Tap Open menu to see what's available there.")
    app, wa = build(model, MemoryStore())
    await deliver(app, wa, "Any vegan places in Salisbury?")
    assert wa.sent == [card(f"{BASE}/town/salisbury?via=wa", "Tap Open menu to see what's available there.")]


async def test_status_question_never_reaches_the_model():
    model = ScriptedModel("never")
    app, wa = build(model, MemoryStore())
    app.state.ordelo_wa_runtime.inbound._progress.reply = _status_reply
    await deliver(app, wa, "where is my order?")
    assert model.inputs == [] and wa.sent == [{"to": PHONE, "text": "status reply"}]


async def _status_reply(kind, sender, text):
    return "status reply" if kind == "status" else None


@pytest.mark.parametrize("make", [
    lambda: ScriptedModel(error=RuntimeError("provider 500")),
    lambda: ScriptedModel("Delivery is £2.50."),                       # ungrounded number
    lambda: ScriptedModel("Open https://example.com"),                # link
    lambda: ScriptedModel("Sure!", delay=1.0),                        # deadline
])
async def test_model_failure_sends_exactly_the_fixed_card(make):
    model = make()
    responder = Responder(model, deadline=0.05)
    store = MemoryStore()
    app, wa = build(store=store, responder=responder)
    await deliver(app, wa, "Can I collect instead?")
    assert wa.sent == [card(f"{BASE}/town?via=wa")] and store.menus == [PHONE]


async def test_missing_model_configuration_sends_the_fixed_card():
    store = MemoryStore()
    app, wa = build(store=store)
    await deliver(app, wa, "Can I collect instead?")
    assert wa.sent == [card(f"{BASE}/town?via=wa")]


async def test_private_looking_question_never_reaches_the_model():
    model = ScriptedModel("never")
    app, wa = build(model, MemoryStore())
    await deliver(app, wa, "Can you deliver to 12 High Street?")
    assert model.inputs == [] and wa.sent == [card(f"{BASE}/town?via=wa")]


async def test_quota_and_in_flight_cap():
    clock = [0.0]
    model = ScriptedModel(*["Choose your town."] * 3)
    responder = Responder(model, quota=2, window=600, clock=lambda: clock[0])
    assert await responder(PHONE, [], "food?") and await responder(PHONE, [], "food?")
    assert await responder(PHONE, [], "food?") is None  # third within the window
    assert await responder("447700900002", [], "food?") is not None  # another chat is unaffected
    clock[0] = 601
    model.answers.append("Choose your town.")
    assert await responder(PHONE, [], "food?") is not None

    slow = ScriptedModel("a", "b", delay=0.2)
    capped = Responder(slow, in_flight=1)
    first = asyncio.create_task(capped("447700900003", [], "food?"))
    await asyncio.sleep(0.01)
    assert await capped("447700900004", [], "food?") is None
    assert await first == "a"


async def test_ambiguous_send_is_not_retried():
    model = ScriptedModel("Choose your town.")
    app, wa = build(model, MemoryStore())
    calls = []

    async def failing(**kw):
        calls.append(kw)
        raise RuntimeError("timeout after send")

    wa.send_message = failing
    with pytest.raises(RuntimeError):
        await deliver(app, wa, "Can I collect instead?")
    assert len(calls) == 1


# --- real Postgres ------------------------------------------------------------------------------------------------

@db_only
async def test_context_survives_a_fresh_store(pool):  # noqa: F811
    first = ConversationStore(_provider(pool))
    await first.record_menu(PHONE)
    model = ScriptedModel("Yes, collection works. Choose your town.", "No, collection never needs a postcode.")
    responder = Responder(model)
    q1 = "Can I collect instead?"
    assert await first.followup(PHONE, q1, lambda t: responder(PHONE, t, q1)) == "Yes, collection works. Choose your town."
    restarted = ConversationStore(_provider(pool))  # a fresh app instance
    q2 = "Do I need a postcode for that?"
    assert await restarted.followup(PHONE, q2, lambda t: responder(PHONE, t, q2)) == "No, collection never needs a postcode."
    assert ("HumanMessage", q1) in model.inputs[1]
    tid = (await first.record_menu(PHONE)).thread_id
    turns = (await _state(pool, tid))["turns"]
    assert [t["role"] for t in turns] == ["event", "user", "assistant", "user", "assistant", "event"]
    assert PHONE not in repr(turns)


@db_only
async def test_model_holds_no_connection_with_a_single_slot_pool(pool):  # noqa: F811
    from psycopg_pool import AsyncConnectionPool
    import os

    one = AsyncConnectionPool(os.environ["ORDELO_TEST_DB_URI"], kwargs={"autocommit": True}, min_size=1, max_size=1,
                              open=False)
    await one.open()
    try:
        async def respond(turns):
            async with one.connection(timeout=1):  # would time out if the store still held the only connection
                return "Choose your town."
        store = ConversationStore(_provider(one))
        assert await store.followup(PHONE, "food?", respond) == "Choose your town."
    finally:
        await one.close()


@db_only
async def test_competing_write_during_inference_drops_the_answer(pool):  # noqa: F811
    store, other = ConversationStore(_provider(pool)), ConversationStore(_provider(pool))  # two processes

    async def respond(turns):
        await other.record_menu(PHONE)  # the thread advances while the model runs
        return "Choose your town."

    assert await store.followup(PHONE, "food?", respond) is None
    tid = (await other.record_menu(PHONE)).thread_id
    assert all(t["role"] == "event" for t in (await _state(pool, tid))["turns"])


@db_only
async def test_thread_closed_during_inference_drops_the_answer_and_writes_no_successor(pool):  # noqa: F811
    store = ConversationStore(_provider(pool))
    tid = (await store.record_menu(PHONE)).thread_id

    async def respond(turns):
        await store.close(tid)
        return "Choose your town."

    assert await store.followup(PHONE, "food?", respond) is None
    async with pool.connection() as conn:
        rows = await (await conn.execute("SELECT count(*) FROM public.thread WHERE agent='ORDELO_WA'")).fetchone()
    assert rows[0] == 1  # closed and not reopened; no successor created by the dropped answer


def test_unused_imports_kept_for_fixtures():
    assert FakeConfigDb and messages
