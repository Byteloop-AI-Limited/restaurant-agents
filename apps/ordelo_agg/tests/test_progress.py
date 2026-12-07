from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
