"""Rider-location wake route tests for claim, one-send delivery, notes, and completion.
  Functions/Classes
    . RiderLocationDb
  Key Functions:
    . test_wake_claims_sends_notes_and_finishes - exercises the public wake route without a model run
"""

from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from ordelo_wa_agent.graph import RunContext

from test_app import PHONE, FakeConfigDb, build, runner


ORDER = "BNAT-ABCD-12"


class RiderLocationDb(FakeConfigDb):
    def __init__(self):
        super().__init__()
        self.claims = {}
        self.finished = []

    def rpc(self, name, args):
        if name == "ordelo_wa_rider_location_claim":
            result = self.claims.pop(args["p_ticket"], {"result": "missing"})
        elif name == "ordelo_wa_rider_location_finish":
            self.finished.append(args)
            result = {"result": "delivered" if args["p_sent"] else "send_failed"}
        else:
            return super().rpc(name, args)
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=result))


async def prepared(db):
    app, wa = build(db=db)
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    await graph.run(
        RunContext(PHONE, thread), persist_only=True,
        state_update_dict={"order_number": ORDER, "reply_to_msg_id": "wamid.receipt"},
    )
    return app, wa, graph, thread


def claim(ticket, thread, *, result="claimed"):
    if result != "claimed":
        return {"result": result}
    return {
        "result": "claimed", "ticket": ticket, "destination": PHONE, "chat_thread_id": thread,
        "order_number": ORDER, "latitude": 51.4, "longitude": -0.1, "source": "restaurant_confirmation",
        "observed_at": "2026-12-14T12:41:00Z",
    }


async def test_wake_claims_sends_notes_and_finishes():
    db = RiderLocationDb()
    app, wa, graph, thread = await prepared(db)
    ticket = str(uuid4())
    db.claims[ticket] = claim(ticket, thread)
    with TestClient(app) as client:
        assert client.post("/rider-location-wake", headers={"X-Ordelo-Location": ticket}).status_code == 204
    assert wa.sent == [{"to": PHONE, "latitude": 51.4, "longitude": -0.1,
                        "name": "Collected from the restaurant at 12:41", "address": None,
                        "reply_to_message_id": "wamid.receipt"}]
    state = await graph.snapshot(thread)
    assert state["rider_pins"] == {ORDER: "2026-12-14T12:41:00Z"}
    assert any(isinstance(message, AIMessage) and "taken at 12:41 UK time" in message.content
               for message in state["messages"])
    assert db.finished == [{"p_ticket": ticket, "p_sent": True}]


async def test_expired_wake_sends_nothing():
    db = RiderLocationDb()
    app, wa, graph, thread = await prepared(db)
    ticket = str(uuid4())
    db.claims[ticket] = claim(ticket, thread, result="expired")
    with TestClient(app) as client:
        assert client.post("/rider-location-wake", headers={"X-Ordelo-Location": ticket}).status_code == 204
    assert wa.sent == [] and db.finished == []


async def test_send_failure_finishes_false_without_retry():
    db = RiderLocationDb()
    app, wa, graph, thread = await prepared(db)

    async def fail(**kwargs):
        wa.sent.append(kwargs)
        raise RuntimeError("provider")

    wa.send_location = fail
    ticket = str(uuid4())
    db.claims[ticket] = claim(ticket, thread)
    with TestClient(app) as client:
        assert client.post("/rider-location-wake", headers={"X-Ordelo-Location": ticket}).status_code == 204
    assert len(wa.sent) == 1 and db.finished == [{"p_ticket": ticket, "p_sent": False}]


def test_bad_location_header_is_validation_error():
    app, _ = build(db=RiderLocationDb())
    with TestClient(app) as client:
        assert client.post("/rider-location-wake", headers={"X-Ordelo-Location": "bad"}).status_code == 422
