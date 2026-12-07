"""Peer idle close: /conversation-idle-wake from the stale-thread job's peer branch.

The posted ids are hints; the peer acts only on what ordelo_wa_idle_claim returns (recipient included).
"""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ordelo_wa_agent.app import create_ordelo_wa_app
from ordelo_wa_agent.idle import IdleWake, parse_wake

from test_app import FakeConfigDb, FakeWa, make_settings, values

T1 = "ORDELO_WA-6f1c2a8e-3b7d-4c1a-9e2f-0a1b2c3d4e51"
T2 = "ORDELO_WA-6f1c2a8e-3b7d-4c1a-9e2f-0a1b2c3d4e52"
T3 = "ORDELO_WA-6f1c2a8e-3b7d-4c1a-9e2f-0a1b2c3d4e53"


class ClaimDb(FakeConfigDb):
    def __init__(self, claims):
        super().__init__()
        self.claims, self.claimed = claims, []

    def rpc(self, name, args):
        if name != "ordelo_wa_idle_claim":
            return super().rpc(name, args)
        self.claimed.append(args["p_thread_id"])
        out = self.claims[args["p_thread_id"]]
        if isinstance(out, Exception):
            def boom():
                raise out
            return SimpleNamespace(execute=boom)
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=out))


class FakeIssuer:
    def __init__(self):
        self.issued = []

    async def issue(self, sender, thread_id):
        self.issued.append((sender, thread_id))
        return "issued"


@pytest.mark.parametrize("body,ids", [
    ({"thread_ids": [T1, T2, T1]}, [T1, T2]), ({"thread_ids": []}, []),
    ({"thread_ids": ["SFCS-x"]}, None), ({"thread_ids": [T1.upper()]}, None), ({"thread_ids": "T1"}, None),
    ({"thread_ids": [T1] * 201}, None), ([], None), ({}, None),
])
def test_parse_wake(body, ids):
    assert parse_wake(body) == ids


async def test_claim_decides_and_one_failure_does_not_stop_the_rest():
    db = ClaimDb({T1: {"result": "ask", "recipient": "447700900401", "thread_id": T1},
                  T2: RuntimeError("db"), T3: {"result": "closed", "thread_id": T3}})
    issuer = FakeIssuer()
    counts = await IdleWake(db, issuer).run([T1, T2, T3])
    assert db.claimed == [T1, T2, T3]
    assert issuer.issued == [("447700900401", T1)]  # recipient from the claim, never from the wake
    assert counts == {"card_issued": 1, "error": 1, "closed": 1}


@pytest.mark.parametrize("result", ["not_idle", "pending", "invalid"])
async def test_nothing_is_sent_unless_the_claim_says_ask(result):
    issuer = FakeIssuer()
    await IdleWake(ClaimDb({T1: {"result": result}}), issuer).run([T1])
    assert issuer.issued == []


def build(db, store=None):
    holder = {}

    def wa_factory(settings, app):
        holder["wa"] = FakeWa("inbox")
        return holder["wa"]

    app = create_ordelo_wa_app(settings_loader=lambda: make_settings(values(1001), db), wa_factory=wa_factory,
                               conversation_factory=lambda s: store)
    return app, holder["wa"]


def test_route_accepts_and_runs_claims_in_the_background():
    db = ClaimDb({T1: {"result": "closed", "thread_id": T1}})
    app, wa = build(db)
    with TestClient(app) as client:
        resp = client.post("/conversation-idle-wake", json={"job_run_id": "x", "thread_ids": [T1]})
        assert resp.status_code == 202 and resp.json() == {"accepted": 1}
        assert client.post("/conversation-idle-wake", json={"thread_ids": ["SFCS-x"]}).status_code == 400
        assert client.post("/conversation-idle-wake", content=b"not json").status_code == 400
    assert db.claimed == [T1] and wa.sent == []


def test_ask_without_a_conversation_store_sends_nothing():
    db = ClaimDb({T1: {"result": "ask", "recipient": "447700900401", "thread_id": T1}})
    app, wa = build(db, store=None)
    with TestClient(app) as client:
        client.post("/conversation-idle-wake", json={"thread_ids": [T1]})
    assert wa.sent == []
