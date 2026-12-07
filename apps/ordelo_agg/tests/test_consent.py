"""Ordelo marketing consent and dual STOP on the peer.

Unit: strict callback payload, card buttons, STOP routing and failure copy. Real PyWa webhook: an interactive
button_reply carrying the emitted payload reaches only the peer consent handler, a restaurant /SelectConsent payload
never does, and the acknowledgement follows the store's committed result. Real Postgres (local throwaway): issue,
tap, close of exactly the original thread with its close event, and stale taps after new activity or STOP.
"""

import json
from types import SimpleNamespace

import pytest

from ordelo_wa_agent import progress as progress_module
from ordelo_wa_agent.app import create_ordelo_wa_app
from ordelo_wa_agent.consent import (ACTION, NO_ACK, QUESTION, YES_ACK, ConsentCallback, ConsentData, ConsentIssuer,
                                     card_buttons, token_hash)
from ordelo_wa_agent.conversation import ConversationStore

from test_app import PHONE, FakeConfigDb, FakeWa, build, deliver, make_settings, values
from test_conversation import _provider, _state, db_only, pool  # noqa: F401  (fixture)

TOKEN = "A" * 43


def payload(**over):
    base = {"a": ACTION, "v": 1, "r": "yes", "t": TOKEN}
    base.update(over)
    return json.dumps(base, separators=(",", ":"))


# --- payload and card ---------------------------------------------------------------------------------------------

def test_payload_round_trip_and_size():
    yes, no = card_buttons(TOKEN, "B" * 43)
    assert (yes.title, no.title) == ("Yes", "No")
    assert len(yes.callback_data) <= 256
    assert ConsentData.parse(yes.callback_data) == ConsentData(a=ACTION, v=1, r="yes", t=TOKEN)
    assert ConsentData.parse(no.callback_data).r == "no"


@pytest.mark.parametrize("raw", [
    payload(a="/SelectConsent"), payload(v=2), payload(r="YES"), payload(r="maybe"), payload(t="short"),
    payload(t="A" * 42 + "!"), payload(extra="x"), json.dumps({"a": ACTION, "v": "1", "r": "yes", "t": TOKEN}),
    "not json", None, "x" * 300,
])
def test_strict_payload_rejects(raw):
    assert ConsentData.parse(raw) is None


# --- STOP ---------------------------------------------------------------------------------------------------------

async def test_bare_stop_calls_dual_stop_and_aliases_stay_order_only():
    db = FakeConfigDb()
    app, wa = build(db=db)
    await deliver(app, wa, "STOP", mid="m1")
    await deliver(app, wa, "unsubscribe", mid="m2")
    assert db.stops == ["ordelo_wa_dual_stop", "ordelo_wa_stop"]
    assert [s["text"] for s in wa.sent] == [progress_module.STOP_ALL, progress_module.STOP]


async def test_failed_stop_never_claims_success_or_sends_a_card():
    db = FakeConfigDb()

    def broken(name, args):
        raise RuntimeError("db down")

    db.rpc = broken
    app, wa = build(db=db)
    await deliver(app, wa, "STOP")
    assert wa.sent == [{"to": PHONE, "text": progress_module.STOP_FAILED}]


# --- callback handler ---------------------------------------------------------------------------------------------

class FakeStore:
    def __init__(self, result="yes"):
        self.result, self.calls = result, []

    async def consent(self, sender, digest, context):
        self.calls.append((sender, digest, context))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def tap(data, sender=PHONE, inbox="1001", context="wamid.card"):
    return SimpleNamespace(data=data, from_user=SimpleNamespace(wa_id=sender),
                           metadata=SimpleNamespace(phone_number_id=inbox),
                           reply_to_message=SimpleNamespace(message_id=context))


@pytest.mark.parametrize("result,ack", [("yes", YES_ACK), ("no", NO_ACK), ("stale", None)])
async def test_callback_acknowledges_only_the_committed_result(result, ack):
    wa, store = FakeWa("inbox"), FakeStore(result)
    handler = ConsentCallback(make_settings(values(1001)), wa, store)
    await handler(wa, tap(payload()))
    assert store.calls == [(PHONE, token_hash(TOKEN), "wamid.card")]
    if ack:
        assert wa.sent == [{"to": PHONE, "text": ack}]
    else:
        assert wa.sent[0]["text"] not in (YES_ACK, NO_ACK)


@pytest.mark.parametrize("change", [
    {"data": payload(r="nope")}, {"sender": "+447700900123"}, {"inbox": "2002"}, {"data": payload(a="/SelectConsent")},
])
async def test_callback_rejects_before_any_write(change):
    wa, store = FakeWa("inbox"), FakeStore()
    handler = ConsentCallback(make_settings(values(1001)), wa, store)
    await handler(wa, tap(change.get("data", payload()), sender=change.get("sender", PHONE),
                          inbox=change.get("inbox", "1001")))
    assert store.calls == [] and wa.sent == []


async def test_callback_on_a_foreign_client_is_ignored():
    wa, store = FakeWa("inbox"), FakeStore()
    await ConsentCallback(make_settings(values(1001)), wa, store)(FakeWa("other"), tap(payload()))
    assert store.calls == []


async def test_write_failure_sends_no_acknowledgement():
    wa, store = FakeWa("inbox"), FakeStore(RuntimeError("db"))
    await ConsentCallback(make_settings(values(1001)), wa, store)(wa, tap(payload()))
    assert wa.sent == []


def _button_update(data, message_id="wamid.tap1", context="wamid.card"):
    value = {
        "metadata": {"display_phone_number": "441111111111", "phone_number_id": "1001"},
        "contacts": [{"wa_id": PHONE, "profile": {"name": "Test Customer"}}],
        "messages": [{"from": PHONE, "id": message_id, "timestamp": "1700000000", "type": "interactive",
                      "context": {"from": "441111111111", "id": context},
                      "interactive": {"type": "button_reply", "button_reply": {"id": data, "title": "Yes"}}}],
    }
    return json.dumps({"entry": [{"id": "test-account", "changes": [{"field": "messages", "value": value}]}]}).encode()


@pytest.mark.parametrize("data,reaches", [(payload(), True), (payload(a="/SelectConsent"), False),
                                          ('{"action":"/SelectConsent","response":"yes"}', False)])
async def test_real_pywa_button_reply_reaches_only_the_peer_handler(monkeypatch, data, reaches):
    from unittest.mock import AsyncMock

    from pywa_async import WhatsApp

    send_message = AsyncMock()
    monkeypatch.setattr(WhatsApp, "send_message", send_message)
    store = FakeStore("no")
    app = create_ordelo_wa_app(settings_loader=lambda: make_settings(values(1001)), conversation_factory=lambda s: store)
    wa = app.state.ordelo_wa_runtime.wa_client
    _, status = await wa.webhook_update_handler(update=_button_update(data))
    assert status == 200
    assert bool(store.calls) is reaches
    if reaches:
        assert store.calls == [(PHONE, token_hash(TOKEN), "wamid.card")]
        assert send_message.await_args.kwargs == {"to": PHONE, "text": NO_ACK}
    else:
        assert not any(c.kwargs.get("text") in (YES_ACK, NO_ACK) for c in send_message.await_args_list)


# --- real Postgres ------------------------------------------------------------------------------------------------

class SentWa(FakeWa):
    async def send_message(self, **kwargs):
        await super().send_message(**kwargs)
        return SimpleNamespace(id="wamid.card")


@pytest.fixture
async def consent_pool(pool):  # noqa: F811
    from pathlib import Path

    sql = Path(__file__).resolve().parents[4] / "OrdeloAgent/ordelo_datamodels/notifications/ordelo_wa_consent.sql"
    threads = Path(__file__).resolve().parents[4] / "OrdeloAgent/ordelo_datamodels/agent_threads/ordelo_wa_threads.sql"
    async with pool.connection() as conn:
        await conn.execute("DROP TABLE IF EXISTS public.ordelo_wa_marketing_consent CASCADE")
        await conn.execute("CREATE TABLE IF NOT EXISTS public.ordelo_wa_subscription (destination text, stopped_at timestamptz)")
        await conn.execute(sql.read_text())
        await conn.execute(threads.read_text())
    yield pool


@db_only
@pytest.mark.parametrize("button,choice", [(0, "yes"), (1, "no")])
async def test_issue_tap_closes_exactly_the_original_thread(consent_pool, button, choice):
    store = ConversationStore(_provider(consent_pool))
    tid = (await store.record_menu(PHONE)).thread_id
    wa = SentWa("inbox")
    assert await ConsentIssuer(wa, store).issue(PHONE, tid) == "issued"
    (card,) = wa.sent
    assert card["text"] == QUESTION
    handler = ConsentCallback(make_settings(values(1001)), wa, store)
    data = card["buttons"][button].callback_data
    await handler(wa, tap(data))
    assert wa.sent[-1]["text"] == (YES_ACK if choice == "yes" else NO_ACK)
    turns = (await _state(consent_pool, tid))["turns"]
    assert turns[-1] == {"role": "event", "kind": "consent", "choice": choice, "closed": True}
    nxt = await store.record_menu(PHONE)
    assert nxt.result == "created" and nxt.thread_id != tid
    await handler(wa, tap(data))  # replayed tap
    assert wa.sent[-1]["text"] not in (YES_ACK, NO_ACK)


@db_only
async def test_new_message_before_the_tap_makes_it_stale(consent_pool):
    store = ConversationStore(_provider(consent_pool))
    tid = (await store.record_menu(PHONE)).thread_id
    wa = SentWa("inbox")
    await ConsentIssuer(wa, store).issue(PHONE, tid)
    yes = wa.sent[0]["buttons"][0].callback_data
    await store.record_menu(PHONE)  # the customer said hi again
    await ConsentCallback(make_settings(values(1001)), wa, store)(wa, tap(yes))
    assert wa.sent[-1]["text"] not in (YES_ACK, NO_ACK)
    assert (await store.record_menu(PHONE)).thread_id == tid  # still the same open conversation
