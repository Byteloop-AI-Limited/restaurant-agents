"""Run the peer graph against the real allocator and checkpointer in disposable local Postgres."""

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse
from uuid import uuid4

import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from ordelo_wa_agent.app import create_ordelo_wa_app
from ordelo_wa_agent.consent import NO_ACK, YES_ACK

from test_app import PHONE, FakeModel, FakeWa, call, deliver, make_settings, runner, values
from test_conversation import ClaimDb, event, state

URI = os.environ.get("ORDELO_TEST_DB_URI")
SQL = Path(__file__).resolve().parents[4] / "OrdeloAgent/ordelo_datamodels"
pytestmark = pytest.mark.skipif(
    not (URI and urlparse(URI).hostname in {"localhost", "127.0.0.1", "::1"} and SQL.is_dir()),
    reason="requires ORDELO_TEST_DB_URI for disposable local Postgres and the OrdeloAgent checkout",
)


@pytest.fixture
async def pg():
    import psycopg
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg_pool import AsyncConnectionPool

    name = f"peer_test_{uuid4().hex}"
    async with await psycopg.AsyncConnection.connect(URI, autocommit=True) as admin:
        await admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        conninfo = make_conninfo(URI, dbname=name)
        try:
            async with await psycopg.AsyncConnection.connect(conninfo, autocommit=True) as conn:
                await conn.execute("""CREATE TABLE public.thread (
                    thread_id text PRIMARY KEY, agent text, recipient varchar(15),
                    is_active boolean, retain_thread boolean DEFAULT false,
                    dt date DEFAULT current_date, dtts timestamp DEFAULT current_timestamp,
                    last_access_dtts timestamp DEFAULT current_timestamp
                );
                CREATE TABLE public.ordelo_wa_subscription (destination text, stopped_at timestamptz);
                CREATE TABLE public.ordelo_config (config_key text PRIMARY KEY, config_value text);
                """)
                for role in ("anon", "authenticated", "service_role"):
                    await conn.execute(
                        f"DO $$ BEGIN CREATE ROLE {role} NOLOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$"
                    )
                await conn.execute((SQL / "agent_threads/ordelo_wa_threads.sql").read_text())
                await conn.execute((SQL / "notifications/ordelo_wa_consent.sql").read_text())
                await AsyncPostgresSaver(conn).setup()
            async with AsyncConnectionPool(
                conninfo, kwargs={"autocommit": True, "prepare_threshold": 0},
                min_size=1, max_size=1, open=False,
            ) as pool:
                async def get_pool():
                    return pool

                yield SimpleNamespace(get_pool=get_pool)
        finally:
            await admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def postgres_app(pg, model, db, wa):
    from dataclasses import replace

    return create_ordelo_wa_app(
        settings_loader=lambda: replace(make_settings(values(1001), db), pg=pg),
        wa_factory=lambda *_: wa, model_factory=lambda _: model,
    )


async def test_pg_checkpoint_event_and_customer_turn_resume_across_app_instances(pg):
    db, wa = ClaimDb(), FakeWa("first")
    app = postgres_app(pg, FakeModel(call("send_welcome_message")), db, wa)
    await deliver(app, wa, "Hello")
    thread = await runner(app).threads.current(PHONE)
    assert (await state(app))["welcomed"]
    ticket = event(db, thread, 2)
    await runner(app).services.progress.order_event(ticket, runner(app))
    assert len(wa.sent) == 1
    replacement = postgres_app(pg, FakeModel(call("send_options", text="We are preparing it.", options=["Open menu"])),
                               db, wa)
    await deliver(replacement, wa, "Any news?", mid="m2")
    assert await runner(replacement).threads.current(PHONE) == thread
    snapshot = await state(replacement)
    assert snapshot["retain_thread"] and len(wa.sent) == 2
    assert snapshot["linked_orders"]
    assert any("restaurant_accepted" in msg.content for msg in snapshot["messages"])


async def test_pg_allocator_serialises_first_turns(pg):
    app = postgres_app(pg, None, ClaimDb(), FakeWa("test"))
    threads = runner(app).threads
    first, second = await asyncio.gather(threads.allocate(PHONE, touch=True), threads.allocate(PHONE, touch=True))
    assert first["thread_id"] == second["thread_id"]
    assert {first["result"], second["result"]} == {"created", "resumed"}


@pytest.mark.parametrize("choice", ["yes", "no"])
async def test_pg_consent_card_closes_only_its_issuing_thread(pg, choice):
    wa = FakeWa("test")
    model = FakeModel(call("send_welcome_message"), call("capture_marketing_consent"))
    app = postgres_app(pg, model, ClaimDb(), wa)
    graph = runner(app)
    await deliver(app, wa, "Hi")
    thread = await graph.threads.current(PHONE)
    pool = await pg.get_pool()
    async with pool.connection() as conn:
        await conn.execute("UPDATE public.thread SET last_access_dtts = now() - interval '11 min' WHERE thread_id = %s",
                           (thread,))
    await graph.stale_turn(thread, PHONE, "The chat is stale.")
    consent = wa.sent[-1]
    button = next(button for button in consent["buttons"] if button.title.lower() == choice)
    tap = SimpleNamespace(id="choice", from_user=SimpleNamespace(wa_id=PHONE), data=button.callback_data,
                          reply_to_message=SimpleNamespace(message_id="wamid.sent2"))
    await app.state.ordelo_wa_runtime.inbound.callback(wa, tap)
    assert await graph.threads.current(PHONE) is None
    assert (await graph.snapshot(thread))["ask_for_consent"] is False
    assert len(wa.sent) == 3
    assert wa.sent[-1] == {"to": PHONE, "text": YES_ACK if choice == "yes" else NO_ACK}
    assert "STOP" not in YES_ACK
    follow = await graph.threads.allocate(PHONE, touch=True)
    assert follow["thread_id"] != thread


async def test_pg_details_send_keeps_the_order_start_message(pg):
    db, wa = ClaimDb(), FakeWa("test")
    app = postgres_app(pg, None, db, wa)
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=False))["thread_id"]
    ticket = str(uuid4())
    order = "STRK-ABCD-12"
    db.details["ordelo_wa_rich_claim", ticket] = {
        "kind": "code", "destination": PHONE, "chat_thread_id": thread, "thread_started": True,
        "order_number": order, "milestone": {"state": "delivered"},
    }

    await graph.services.progress.details(ticket, graph)

    snapshot = await graph.snapshot(thread)
    assert snapshot["welcomed"] is True
    assert snapshot["retain_thread"] is False
    assert len(wa.sent) == 1
    seed, = snapshot["messages"]
    assert f"started from an update on order {order}" in seed.content
