"""S1a saved-address return: the peer calls the two service-role RPCs with plain sha256 hex digests."""

import hashlib
import re

from types import SimpleNamespace

import pytest

from ordelo_wa_agent.profile_return import CLAIM, ISSUE, ProfileReturn

from test_app import PHONE, FakeModel, build, call, deliver
from test_conversation import ClaimDb

BASE = "https://store.example"


def sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class FakeRpc:
    def __init__(self, result):
        self.result, self.calls = result, []

    async def __call__(self, name, **params):
        self.calls.append((name, params))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


async def base():
    return BASE + "/"


@pytest.mark.parametrize("result,claimed", [("claimed", True), ("limited", False), ("invalid", False)])
async def test_claim_passes_hex_digests_and_returns_code_only_when_claimed(result, claimed):
    rpc, token = FakeRpc({"result": result}), "J" * 43
    code = await ProfileReturn(rpc).claim(PHONE, token)
    (name, params), = rpc.calls
    assert name == CLAIM == "ordelo_wa_return_challenge_claim"
    assert set(params) == {"p_sender", "p_challenge_hash", "p_code_hash"}
    assert params["p_sender"] == PHONE and params["p_challenge_hash"] == sha(token)
    assert re.fullmatch(r"[0-9a-f]{64}", params["p_code_hash"])
    if claimed:
        assert re.fullmatch(r"[0-9]{6}", code) and params["p_code_hash"] == sha(code)
    else:
        assert code is None


@pytest.mark.parametrize("result,issued", [("issued", True), ("limited", False), ("invalid", False)])
async def test_issue_passes_token_digest_and_returns_continuation_url(result, issued):
    rpc = FakeRpc({"result": result})
    url = await ProfileReturn(rpc, base).issue(PHONE)
    (name, params), = rpc.calls
    assert name == ISSUE == "ordelo_wa_return_issue" and set(params) == {"p_sender", "p_token_hash"}
    assert params["p_sender"] == PHONE and re.fullmatch(r"[0-9a-f]{64}", params["p_token_hash"])
    if issued:
        token = url.removeprefix(f"{BASE}/saved-delivery#resume=")
        assert len(token) == 43 and params["p_token_hash"] == sha(token)
    else:
        assert url is None


@pytest.mark.parametrize("result", [RuntimeError("down"), None, [], {"result": None}])
async def test_unavailable_or_malformed_results_send_nothing(result):
    rpc = FakeRpc(result)
    assert await ProfileReturn(rpc, base).claim(PHONE, "J" * 43) is None
    assert await ProfileReturn(rpc, base).issue(PHONE) is None


async def test_issue_without_storefront_makes_no_call():
    rpc = FakeRpc({"result": "issued"})
    assert await ProfileReturn(rpc).issue(PHONE) is None and rpc.calls == []


async def test_return_token_claims_through_the_service_role_rpc():
    class ReturnDb(ClaimDb):
        def rpc(self, name, args):
            if name == CLAIM:
                self.requests.append((name, args))
                return SimpleNamespace(execute=lambda: SimpleNamespace(data={"result": "claimed"}))
            return super().rpc(name, args)

    db, token = ReturnDb(), "K" * 43
    app, wa = build(db=db, model=FakeModel(call("send_welcome_message")))
    await deliver(app, wa, f"Review my Ordelo saved delivery details ORDELO-RETURN-{token}")
    (name, params), = [r for r in db.requests if r[0] == CLAIM]
    code = re.search(r"\b([0-9]{6})\b", wa.sent[0]["text"]).group(1)
    assert params == {"p_sender": PHONE, "p_challenge_hash": sha(token), "p_code_hash": sha(code)}
