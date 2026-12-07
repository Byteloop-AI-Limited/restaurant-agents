"""S1 conversation: the Ordelo menu card and the chat's durable thread.

Unit part (always runs): the card is one native URL button, sent without waiting for conversation storage; storage
failure, a paused allocator or a provider error never changes or repeats the reply; commands never record.

Database part (runs when ORDELO_TEST_DB_URI points at a LOCAL throwaway Postgres, as for OrdeloAgent tests/sql):
the real ordelo_wa_threads.sql and the real pinned AsyncPostgresSaver tables. A fresh store instance resumes the
same thread; every valid sender length gets its own thread; the checkpoint holds only safe menu events.
"""

import asyncio
import os
from pathlib import Path
from urllib.parse import urlparse

import pytest

from ordelo_wa_agent import messages
from ordelo_wa_agent.conversation import MAX_TURNS, ConversationStore, Turn

from test_app import BASE, PHONE, FakeConfigDb, FakeWa, card, deliver, make_settings, values
from ordelo_wa_agent.app import create_ordelo_wa_app


class FakeStore:
    def __init__(self, *, block: asyncio.Event | None = None, fail: bool = False):
        self.calls, self._block, self._fail = [], block, fail

    async def record_menu(self, sender):
        self.calls.append(sender)
        if self._block is not None:
            await self._block.wait()
        if self._fail:
            raise RuntimeError("pool down")
        return Turn("created", "ORDELO_WA-00000000-0000-4000-8000-000000000000")


def build_with(store, db=None):
    holder = {}

    def wa_factory(settings, app):
        holder["wa"] = FakeWa("inbox")
        return holder["wa"]

    app = create_ordelo_wa_app(settings_loader=lambda: make_settings(values(1001), db), wa_factory=wa_factory,
                               conversation_factory=lambda s: store)
    return app, holder["wa"]


async def test_hi_sends_the_card_before_a_paused_allocator_finishes():
    gate = asyncio.Event()
    store = FakeStore(block=gate)
    app, wa = build_with(store)
    task = asyncio.create_task(deliver(app, wa, "hi"))
    for _ in range(20):
        await asyncio.sleep(0)
    assert wa.sent == [card(f"{BASE}/town?via=wa")] and store.calls == [PHONE] and not task.done()
    gate.set()
    await task
    assert len(wa.sent) == 1


@pytest.mark.parametrize("text", ["hi", "menu", "Hi, menu please", "order salisbury", "food SP1 1AA"])
async def test_every_shopping_reply_records_the_turn(text):
    store = FakeStore()
    app, wa = build_with(store)
    await deliver(app, wa, text)
    assert store.calls == [PHONE] and wa.sent[0]["button"] == "Open menu"


async def test_storage_failure_leaves_the_reply_unchanged():
    app, wa = build_with(FakeStore(fail=True))
    await deliver(app, wa, "menu")
    assert wa.sent == [card(f"{BASE}/town?via=wa")]


@pytest.mark.parametrize("text", ["STOP", "thanks", "ORDELO-INV-abcdefghijklmnop1234"])
async def test_commands_and_help_never_touch_the_conversation(text):
    store = FakeStore()
    app, wa = build_with(store)
    await deliver(app, wa, text)
    assert store.calls == [] and "button" not in wa.sent[0]


async def test_configured_image_makes_an_image_card():
    db = FakeConfigDb({"RESTAURANT_MENU_APP_URL": BASE, "ORDELO_WA_MENU_IMAGE_URL": "https://cdn.example.test/o.png"})
    app, wa = build_with(None, db)
    sent = []

    async def send_image(**kw):
        sent.append(kw)

    wa.send_image = send_image
    await deliver(app, wa, "hi")
    assert wa.sent == [] and sent[0]["image"] == "https://cdn.example.test/o.png"
    assert sent[0]["caption"] == messages.WELCOME and sent[0]["buttons"].url == f"{BASE}/town?via=wa"


async def test_button_construction_failure_falls_back_to_one_text(monkeypatch):
    from ordelo_wa_agent import menu_card

    def boom(*args):
        raise ValueError("bad url")

    monkeypatch.setattr(menu_card, "_button", boom)
    app, wa = build_with(None)
    await deliver(app, wa, "hi")
    assert wa.sent == [{"to": PHONE, "text": f"{messages.WELCOME}\n{BASE}/town?via=wa"}]


async def test_provider_error_is_not_retried():
    app, wa = build_with(None)
    calls = []

    async def failing(**kw):
        calls.append(kw)
        raise RuntimeError("timeout after send")

    wa.send_message = failing
    with pytest.raises(RuntimeError):
        await deliver(app, wa, "hi")
    assert len(calls) == 1


async def test_send_failure_still_waits_for_the_record():
    gate = asyncio.Event()
    store = FakeStore(block=gate)
    app, wa = build_with(store)

    async def failing(**kw):
        raise RuntimeError("provider down")

    wa.send_message = failing
    task = asyncio.create_task(deliver(app, wa, "hi"))
    for _ in range(20):
        await asyncio.sleep(0)
    assert not task.done()  # the error waits for the store
    gate.set()
    with pytest.raises(RuntimeError):
        await task


async def test_gate_cancelled_while_queued_leaves_no_entry():
    from ordelo_wa_agent.conversation import _Gate

    gate = _Gate()
    async with gate("a"):
        waiter = asyncio.create_task(gate("a").__aenter__())
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
    assert gate._locks == {}


async def test_storefront_down_sends_the_fixed_unavailable_text_and_still_records():
    store = FakeStore()
    app, wa = build_with(store, FakeConfigDb({}))
    await deliver(app, wa, "hi")
    assert wa.sent == [{"to": PHONE, "text": messages.ENTRY_UNAVAILABLE}] and store.calls == [PHONE]


# --- real Postgres -------------------------------------------------------------------------------------------------

URI = os.environ.get("ORDELO_TEST_DB_URI")
THREADS_SQL = Path(__file__).resolve().parents[4] / "OrdeloAgent/ordelo_datamodels/agent_threads/ordelo_wa_threads.sql"


def _local(uri):
    host = urlparse(uri).hostname or ""
    return host in ("localhost", "127.0.0.1", "::1")


db_only = pytest.mark.skipif(not (URI and _local(URI) and THREADS_SQL.exists()),
                             reason="needs ORDELO_TEST_DB_URI (local throwaway Postgres) and the OrdeloAgent checkout")


@pytest.fixture
async def pool():
    import psycopg
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg_pool import AsyncConnectionPool

    async with await psycopg.AsyncConnection.connect(URI, autocommit=True) as conn:
        await conn.execute("DROP TABLE IF EXISTS public.thread CASCADE")
        await conn.execute("DROP TABLE IF EXISTS checkpoints, checkpoint_blobs, checkpoint_writes, checkpoint_migrations CASCADE")
        await conn.execute("""CREATE TABLE public.thread (thread_id text PRIMARY KEY, agent text, recipient varchar(15),
            is_active boolean, retain_thread boolean DEFAULT false, dt date DEFAULT current_date,
            dtts timestamp DEFAULT current_timestamp, last_access_dtts timestamp DEFAULT current_timestamp)""")
        for role in ("anon", "authenticated", "service_role"):
            await conn.execute(f"DO $$ BEGIN CREATE ROLE {role} NOLOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$")
        await conn.execute(THREADS_SQL.read_text())
        await AsyncPostgresSaver(conn).setup()
    p = AsyncConnectionPool(URI, kwargs={"autocommit": True}, min_size=1, max_size=3, open=False)
    await p.open()
    yield p
    await p.close()


def _provider(p):
    async def get():
        return p
    return get


@db_only
async def test_first_hi_creates_and_a_fresh_store_resumes_the_same_thread(pool):
    first = await ConversationStore(_provider(pool)).record_menu(PHONE)
    again = await ConversationStore(_provider(pool)).record_menu(PHONE)  # e.g. after a restart
    assert first.result == "created" and again == Turn("resumed", first.thread_id)
    state = await _state(pool, first.thread_id)
    assert state == {"turns": [{"role": "event", "kind": "menu"}] * 2}


@db_only
async def test_every_valid_length_gets_an_independent_thread(pool):
    senders = ["1" + "2" * n for n in range(6, 15)] + ["447700900123456", "447700900123999"]
    store = ConversationStore(_provider(pool))
    turns = [await store.record_menu(s) for s in senders]
    assert all(t.result == "created" for t in turns) and len({t.thread_id for t in turns}) == len(senders)
    assert [(await store.record_menu(s)).thread_id for s in senders] == [t.thread_id for t in turns]


@db_only
@pytest.mark.parametrize("bad", ["123456", "1234567890123456", "+447700900123"])
async def test_invalid_sender_writes_nothing(pool, bad):
    assert await ConversationStore(_provider(pool)).record_menu(bad) == Turn("invalid")
    async with pool.connection() as conn:
        assert (await (await conn.execute("SELECT count(*) FROM checkpoints")).fetchone())[0] == 0


@db_only
async def test_concurrent_first_messages_resolve_to_one_thread(pool):
    a, b = ConversationStore(_provider(pool)), ConversationStore(_provider(pool))  # two processes
    t1, t2 = await asyncio.gather(a.record_menu(PHONE), b.record_menu(PHONE))
    assert {t1.result, t2.result} == {"created", "resumed"} and t1.thread_id == t2.thread_id


@db_only
async def test_history_is_bounded_and_a_closed_thread_is_never_reused(pool):
    store = ConversationStore(_provider(pool))
    for _ in range(MAX_TURNS + 3):
        tid = (await store.record_menu(PHONE)).thread_id
    assert len((await _state(pool, tid))["turns"]) == MAX_TURNS
    assert await store.close(tid) == "closed"
    nxt = await store.record_menu(PHONE)
    assert nxt.result == "created" and nxt.thread_id != tid
    assert await _state(pool, nxt.thread_id) == {"turns": [{"role": "event", "kind": "menu"}]}


@db_only
async def test_failed_checkpoint_write_rolls_back_the_new_thread(pool):
    class Broken:
        def __init__(self, conn):
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
            self._inner = AsyncPostgresSaver(conn)

        def __getattr__(self, name):
            if name == "aput":
                async def boom(*a, **k):
                    raise RuntimeError("disk full")
                return boom
            return getattr(self._inner, name)

    with pytest.raises(RuntimeError):
        await ConversationStore(_provider(pool), saver_factory=Broken).record_menu("447700900555")
    async with pool.connection() as conn:
        assert (await (await conn.execute("SELECT count(*) FROM public.thread")).fetchone())[0] == 0


async def _state(pool, thread_id):
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from ordelo_wa_agent.conversation import build_state_graph

    async with pool.connection() as conn:
        app = build_state_graph().compile(checkpointer=AsyncPostgresSaver(conn))
        return (await app.aget_state({"configurable": {"thread_id": thread_id}})).values


def test_state_never_carries_inbound_text_or_numbers():
    # The only event the S1 path writes is a constant: no text, number, postcode, token or provider id.
    import inspect
    from ordelo_wa_agent import conversation

    src = inspect.getsource(conversation.ConversationStore.record_menu)
    assert '{"role": "event", "kind": "menu"}' in src
