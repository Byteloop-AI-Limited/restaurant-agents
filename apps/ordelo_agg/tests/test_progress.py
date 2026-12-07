from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ordelo_wa_agent.progress import Progress


class Db:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def rpc(self, name, params):
        self.calls.append((name, params))
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.result.get(name)))


async def test_link_and_lookup_share_only_capped_order_state():
    token = "a" * 43
    state = {"state": "preparing", "order_number": "STRK-TEST-11", "pickup": "18:30", "collection": True, "private_code": "42"}
    db = Db({"ordelo_wa_redeem_invitation": state, "ordelo_wa_status": [state]})
    progress = Progress(db, AsyncMock())
    sender = "447700900001"
    linked = await progress.reply("invitation", sender, f"Get updates ORDELO-INV-{token}")
    answer = await progress.reply("shopping", sender, "where is STRK-TEST-11?")
    for message in (linked, answer):
        assert "18:30" in message and "42" not in message
    assert db.calls == [
        ("ordelo_wa_redeem_invitation", {"p_invite_hash": sha256(token.encode()).hexdigest(), "p_sender": sender}),
        ("ordelo_wa_status", {"p_sender": sender, "p_order_number": "STRK-TEST-11"}),
    ]


async def test_ambiguous_provider_attempt_recorded_without_resend():
    state = {"state": "delivered", "order_number": "STRK-TEST-11", "destination": "447700900001"}
    db = Db({"ordelo_wa_claim": state})
    wa = SimpleNamespace(send_message=AsyncMock(side_effect=TimeoutError))
    progress = Progress(db, wa)
    await progress.deliver("ticket")
    db.result["ordelo_wa_claim"] = None
    await progress.deliver("ticket")
    wa.send_message.assert_awaited_once()
    assert db.calls[-2:] == [
        ("ordelo_wa_finish", {"p_ticket": "ticket", "p_accepted": False}),
        ("ordelo_wa_claim", {"p_ticket": "ticket"}),
    ]


async def test_saved_details_code_goes_only_to_the_claiming_chat(monkeypatch):
    import re

    from ordelo_wa_agent import progress as module
    from ordelo_wa_agent.intent import classify

    token = "b" * 43
    text = f"Use my Ordelo saved details ORDELO-ME-{token}"
    assert classify(text).kind == "saved_details"  # never shopping, never an invitation
    monkeypatch.setattr(module.secrets, "randbelow", lambda n: 42)
    db = Db({"ordelo_wa_profile_check_claim": True})
    sender = "447700900001"
    reply = await Progress(db, AsyncMock()).reply("saved_details", sender, text)
    assert re.search(r"\b000042\b", reply) and "never ask" in reply
    assert db.calls == [("ordelo_wa_profile_check_claim", {
        "p_token_hash": sha256(token.encode()).hexdigest(), "p_sender": sender,
        "p_code_hash": sha256(b"000042").hexdigest()})]
    db.result["ordelo_wa_profile_check_claim"] = False
    refused = await Progress(db, AsyncMock()).reply("saved_details", sender, text)
    assert "000042" not in refused and "checkout page" in refused
    assert await Progress(db, AsyncMock()).reply("saved_details", sender, "ORDELO-ME-short") == module.CODE_REFUSED


async def test_details_wake_sends_code_then_summary_and_answers_include_details(monkeypatch):
    import re

    from ordelo_wa_agent import progress as module

    monkeypatch.setattr(module.secrets, "randbelow", lambda n: 7)
    details = {"restaurant": "Strikers Sports Bar", "phone": "01689000000",
               "items": [{"name": "TEST3100", "quantity": 2}], "total": 19.0}
    db = Db({"ordelo_wa_rich_claim": {"kind": "code", "destination": "447700900001", "order_number": "STRK-TEST-11"}})
    wa = SimpleNamespace(send_message=AsyncMock())
    await Progress(db, wa).details("T1")
    assert re.search(r"\b000007\b", wa.send_message.await_args.kwargs["text"])
    assert db.calls[-1] == ("ordelo_wa_rich_claim", {"p_ticket": "T1", "p_code_hash": sha256(b"000007").hexdigest()})
    db.result["ordelo_wa_rich_claim"] = {"kind": "summary", "destination": "447700900001",
                                         "order_number": "STRK-TEST-11", "details": details}
    await Progress(db, wa).details("T1")
    summary = wa.send_message.await_args.kwargs["text"]
    assert "2 × TEST3100" in summary and "Total £19.00" in summary and "01689000000" in summary
    db.result["ordelo_wa_rich_claim"] = None
    await Progress(db, wa).details("T1")
    assert wa.send_message.await_count == 2
    state = {"state": "preparing", "order_number": "STRK-TEST-11", "collection": True, "details": details}
    db.result["ordelo_wa_status"] = [state]
    answer = await Progress(db, AsyncMock()).reply("shopping", "447700900001", "what did I order STRK-TEST-11?")
    assert "2 × TEST3100" in answer and "address and delivery code are on your order page" in answer


# --- private releases (ADR-0027) ------------------------------------------------------------------------------------

class FakeStorefront:
    def __init__(self, base="https://order.example"):
        self.value = base

    async def base(self):
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


CHAT_CLAIM = {"destination": "447700900001", "order_number": "STRK-TEST-11"}


async def test_verified_wake_sends_summary_link_and_handover_code_as_separate_messages(monkeypatch):
    from ordelo_wa_agent import progress as module

    monkeypatch.setattr(module.secrets, "token_urlsafe", lambda n: "T" * 43)
    db = Db({"ordelo_wa_rich_claim": {"kind": "summary", **CHAT_CLAIM, "details": {"items": []}},
             "ordelo_wa_private_link_claim": {"kind": "link", **CHAT_CLAIM},
             "ordelo_wa_handover_claim": {"kind": "handover", **CHAT_CLAIM, "code": "4321"}})
    wa = SimpleNamespace(send_message=AsyncMock())
    await Progress(db, wa, FakeStorefront()).details("T1")
    texts = [c.kwargs["text"] for c in wa.send_message.await_args_list]
    assert len(texts) == 3 and all(c.kwargs["to"] == "447700900001" for c in wa.send_message.await_args_list)
    assert wa.send_message.await_args_list[1].kwargs["buttons"].url == "https://order.example/o/" + "T" * 43
    assert "4321" not in texts[1] and "/o/" not in texts[1]
    assert "4321" in texts[2] and "/o/" not in texts[2]
    assert ("ordelo_wa_private_link_claim", {"p_ticket": "T1", "p_token_hash": sha256(b"T" * 43).hexdigest()}) in db.calls


async def test_code_wake_never_claims_private_releases(monkeypatch):
    db = Db({"ordelo_wa_rich_claim": {"kind": "code", **CHAT_CLAIM}})
    await Progress(db, SimpleNamespace(send_message=AsyncMock()), FakeStorefront()).details("T1")
    assert [c[0] for c in db.calls] == ["ordelo_wa_rich_claim"]


async def test_no_storefront_base_means_no_grant_is_minted():
    db = Db({"ordelo_wa_private_link_claim": {"kind": "link", **CHAT_CLAIM}})
    wa = SimpleNamespace(send_message=AsyncMock())
    await Progress(db, wa, FakeStorefront(ValueError("unset"))).details("T1")
    assert "ordelo_wa_private_link_claim" not in [c[0] for c in db.calls]
    wa.send_message.assert_not_awaited()


async def test_rider_assigned_progress_tries_the_handover_code_once():
    state = {"state": "rider_assigned", "order_number": "STRK-TEST-11", "destination": "447700900001"}
    db = Db({"ordelo_wa_claim": state, "ordelo_wa_handover_claim": {"kind": "handover", **CHAT_CLAIM, "code": "57"}})
    wa = SimpleNamespace(send_message=AsyncMock())
    await Progress(db, wa).deliver("D1")
    assert [c[0] for c in db.calls] == ["ordelo_wa_claim", "ordelo_wa_finish", "ordelo_wa_handover_claim"]
    assert "57" in wa.send_message.await_args_list[-1].kwargs["text"]


async def test_other_progress_states_do_not_claim_the_code():
    state = {"state": "preparing", "order_number": "STRK-TEST-11", "destination": "447700900001"}
    db = Db({"ordelo_wa_claim": state})
    await Progress(db, SimpleNamespace(send_message=AsyncMock())).deliver("D1")
    assert "ordelo_wa_handover_claim" not in [c[0] for c in db.calls]


async def test_private_link_is_one_url_card_and_the_token_matches_the_claim(monkeypatch):
    from ordelo_wa_agent import progress as module

    monkeypatch.setattr(module.secrets, "token_urlsafe", lambda n: "T" * 43)
    db = Db({"ordelo_wa_private_link_claim": {"kind": "link", **CHAT_CLAIM}})
    wa = SimpleNamespace(send_message=AsyncMock())
    await Progress(db, wa, FakeStorefront("https://order.example/")).details("T1")
    (call,) = wa.send_message.await_args_list
    assert "/o/" not in call.kwargs["text"] and "don't forward it" in call.kwargs["text"]
    button = call.kwargs["buttons"]
    assert button.title == "Open order page" and button.url == "https://order.example/o/" + "T" * 43
    assert ("ordelo_wa_private_link_claim", {"p_ticket": "T1", "p_token_hash": sha256(b"T" * 43).hexdigest()}) in db.calls


async def test_private_link_falls_back_to_inline_text_without_logging_it(monkeypatch):
    from loguru import logger

    from ordelo_wa_agent import menu_card, progress as module

    monkeypatch.setattr(module.secrets, "token_urlsafe", lambda n: "T" * 43)
    monkeypatch.setattr(menu_card, "_button", lambda *a: (_ for _ in ()).throw(ValueError("bad")))
    logs = []
    sink = logger.add(lambda m: logs.append(str(m)))
    try:
        db = Db({"ordelo_wa_private_link_claim": {"kind": "link", **CHAT_CLAIM}})
        wa = SimpleNamespace(send_message=AsyncMock())
        await Progress(db, wa, FakeStorefront()).details("T1")
    finally:
        logger.remove(sink)
    (call,) = wa.send_message.await_args_list
    assert call.kwargs["text"].endswith("\nhttps://order.example/o/" + "T" * 43) and "buttons" not in call.kwargs
    assert not any("T" * 43 in line for line in logs)


@pytest.mark.parametrize("state,expected", [
    ({"state": "waiting_for_restaurant"}, "Payment authorised. We’re waiting for the restaurant to accept your order."),
    ({"state": "accepted"}, "The restaurant has accepted your order."),
    ({"state": "looking_for_rider", "pickup": "18:40"},
     "The restaurant is preparing your order. We’re finding a rider. Restaurant pickup estimate: 18:40 UK time."),
    ({"state": "looking_for_rider", "rider_changed": True}, "Your rider couldn’t continue, so we’re finding another rider."),
    ({"state": "rider_assigned", "rider": 1514}, "A rider has been assigned."),
    ({"state": "rider_assigned", "rider": 1516, "rider_changed": True}, "A new rider has been assigned."),
    ({"state": "cancelled", "reason": "no_rider", "payment": "release_pending"},
     "Your order was cancelled because no rider was available. We’re releasing your payment hold."),
    ({"state": "cancelled", "reason": "not_answered", "payment": "released"},
     "The restaurant didn’t confirm your order in time, so it was cancelled. Your payment hold has been released."),
    ({"state": "cancelled", "reason": "restaurant_declined", "payment": "refund_pending"},
     "The restaurant couldn’t accept your order, so it was cancelled. We’re arranging your refund."),
    ({"state": "cancelled", "reason": "no_rider", "payment": "refunded"},
     "Your order was cancelled because no rider was available. Your payment has been refunded."),
    ({"state": "cancelled", "reason": "other", "payment": "bogus"}, "Your order was cancelled."),
    ({"state": "something_new"}, "Your order has an update. Check your order page for details."),
])
def test_render_milestones(state, expected):
    from ordelo_wa_agent.progress import render

    assert render({"order_number": "STRK-TEST-11", "collection": False, **state}) == f"STRK-TEST-11 · {expected}"
