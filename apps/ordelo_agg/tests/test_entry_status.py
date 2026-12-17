"""POST /entry-status: a shopping link is blocked while its chat has an order in progress (retain_thread)."""

import asyncio
import hashlib
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from loguru import logger

from ordelo_wa_agent.graph import RunContext, order_record

from test_app import PHONE, FakeThreads, build, runner

TOKEN_HASH = hashlib.sha256(b"entry-token").hexdigest()
ORDER, OTHER = "STRK-ZFTM-29", "CRDO-YNPY-30"
CHAT_NUMBER = "447700900999"


class EntryThreads(FakeThreads):
    def __init__(self, destinations=None):
        super().__init__()
        self.destinations = {TOKEN_HASH: PHONE} if destinations is None else destinations
        self.lookups = []

    async def entry_destination(self, token_hash):
        self.lookups.append(token_hash)
        return self.destinations.get(token_hash)


def make(threads=None, number=CHAT_NUMBER, delay=0):
    threads = threads or EntryThreads()
    app, wa = build(threads=threads)

    async def current_status(sender, order, *, now=None):
        return {"orders": [{"order_number": order, "state": "preparing"}]}

    runner(app).services.progress.status = current_status

    async def get_business_phone_number():
        await asyncio.sleep(delay)
        if number is None:
            raise RuntimeError("Graph API down")
        return SimpleNamespace(display_phone_number=f"+{number[:2]} {number[2:]}")

    wa.get_business_phone_number = get_business_phone_number
    return app, threads


async def chat(app, *, retain, orders=(), selected=None):
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    linked = {number: order_record(number, {"state": "preparing"}) for number in orders}
    await graph.run(RunContext(PHONE, thread), persist_only=True, state_update_dict={
        "retain_thread": retain, "linked_orders": linked, "selected_order": selected})


def post(app, token_hash=TOKEN_HASH):
    lines = []
    sink = logger.add(lambda message: lines.append(str(message)), level="INFO")
    try:
        with TestClient(app) as client:
            response = client.post("/entry-status", json={"token_hash": token_hash})
    finally:
        logger.remove(sink)
    for line in lines:
        assert PHONE not in line and token_hash not in line
    assert PHONE not in response.text and token_hash not in response.text
    return response, [line for line in lines if "entry_status" in line]


def test_released_collection_order_is_clear():
    app, _ = make()

    async def seed():
        graph = runner(app)
        thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
        order = order_record(ORDER, {"state": "preparing", "collection": True}, released=True)
        await graph.run(RunContext(PHONE, thread), persist_only=True,
                        state_update_dict={"retain_thread": False, "linked_orders": {ORDER: order}})

    asyncio.run(seed())
    assert post(app)[0].json() == {"result": "clear"}


def test_retained_chat_is_in_progress_with_the_selected_order():
    app, threads = make()
    asyncio.run(chat(app, retain=True, orders=(ORDER, OTHER), selected=OTHER))
    response, logs = post(app)
    assert response.status_code == 200
    assert response.json() == {"result": "in_progress", "order_number": OTHER, "chat_number": CHAT_NUMBER}
    assert threads.lookups == [TOKEN_HASH]
    assert len(logs) == 1 and "ordelo_wa: entry_status result=in_progress" in logs[0]


def test_retained_chat_without_a_selection_names_the_open_order():
    app, _ = make()
    asyncio.run(chat(app, retain=True, orders=(ORDER,)))
    assert post(app)[0].json()["order_number"] == ORDER


def test_missing_chat_number_still_reports_in_progress():
    app, _ = make(number=None)
    asyncio.run(chat(app, retain=True, orders=(ORDER,)))
    response, _ = post(app)
    assert response.status_code == 200
    assert response.json() == {"result": "in_progress", "order_number": ORDER, "chat_number": None}


def test_slow_chat_number_still_reports_in_progress(monkeypatch):
    monkeypatch.setattr("ordelo_wa_agent.app.CHAT_NUMBER_BUDGET", 0.05)
    app, _ = make(delay=1)
    asyncio.run(chat(app, retain=True, orders=(ORDER,)))
    response, _ = post(app)
    assert response.status_code == 200
    assert response.json() == {"result": "in_progress", "order_number": ORDER, "chat_number": None}


def test_slow_chat_number_warms_the_cache_for_the_next_call(monkeypatch):
    monkeypatch.setattr("ordelo_wa_agent.app.CHAT_NUMBER_BUDGET", 0.05)
    app, _ = make(delay=0.2)
    asyncio.run(chat(app, retain=True, orders=(ORDER,)))
    with TestClient(app) as client:  # one event loop, so the shielded lookup keeps running between the calls
        first = client.post("/entry-status", json={"token_hash": TOKEN_HASH}).json()
        time.sleep(0.4)
        second = client.post("/entry-status", json={"token_hash": TOKEN_HASH}).json()
    assert first["chat_number"] is None and second["chat_number"] == CHAT_NUMBER
    assert app.state.public_wa_number == CHAT_NUMBER


def test_snapshot_failure_is_503():
    app, _ = make()
    asyncio.run(chat(app, retain=True, orders=(ORDER,)))

    async def broken(thread_id):
        raise RuntimeError(f"checkpointer down for {PHONE}")

    runner(app).snapshot = broken
    response, logs = post(app)
    assert response.status_code == 503
    assert len(logs) == 1 and "ordelo_wa: entry_status result=error error_type=RuntimeError" in logs[0]


@pytest.mark.parametrize("case", ["not_retained", "no_thread", "unknown_token"])
def test_clear(case):
    threads = EntryThreads({} if case == "unknown_token" else None)
    app, _ = make(threads)
    if case == "not_retained":
        asyncio.run(chat(app, retain=False, orders=(ORDER,)))
    response, logs = post(app)
    assert response.status_code == 200 and response.json() == {"result": "clear"}
    assert len(logs) == 1 and "ordelo_wa: entry_status result=clear" in logs[0]


def test_database_error_is_503():
    class Broken(EntryThreads):
        async def entry_destination(self, token_hash):
            raise ConnectionError(f"db down for {PHONE}")

    app, _ = make(Broken())
    response, logs = post(app)
    assert response.status_code == 503
    assert len(logs) == 1 and "ordelo_wa: entry_status result=error error_type=ConnectionError" in logs[0]


def test_slow_lookup_is_503_within_the_budget(monkeypatch):
    monkeypatch.setattr("ordelo_wa_agent.app.ENTRY_STATUS_BUDGET", 0.05)

    class Slow(EntryThreads):
        async def entry_destination(self, token_hash):
            await asyncio.sleep(1)

    app, _ = make(Slow())
    response, logs = post(app)
    assert response.status_code == 503 and "result=error" in logs[0]


@pytest.mark.parametrize("bad", ["", TOKEN_HASH.upper(), TOKEN_HASH[:-1], TOKEN_HASH + "0", "g" * 64])
def test_token_hash_must_be_64_lowercase_hex(bad):
    app, threads = make()
    with TestClient(app) as client:
        assert client.post("/entry-status", json={"token_hash": bad}).status_code == 422
    assert threads.lookups == []


def test_web_chat_shares_the_cached_number():
    app, _ = make()
    with TestClient(app) as client:
        assert client.get("/web-chat").json() == {"number": CHAT_NUMBER}
    assert app.state.public_wa_number == CHAT_NUMBER
    broken, _ = make(number=None)
    with TestClient(broken) as client:
        assert client.get("/web-chat").status_code == 503


def test_entry_status_is_not_in_the_schema():
    app, _ = make()
    assert "/entry-status" not in app.openapi()["paths"]
