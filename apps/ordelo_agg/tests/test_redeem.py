"""Finding 1 (P1): a token turn ends in redeem with one fixed outcome, and Find order is attached by the app."""

import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import SystemMessage

from ordelo_wa_agent import messages
from ordelo_wa_agent.graph import WELCOME_SEED
from ordelo_wa_agent.progress import CODE, NO_ACCESS
from restaurant_agent_runtime.rest_agent.agent_wa_senders import CallbackButtonData

from test_app import BASE, PHONE, FakeModel, build, call, deliver, runner
from test_conversation import ORDER, ClaimDb, state

TOKEN = "K" * 43
FINDER = f"{BASE}/orders/find"


class RedeemDb(ClaimDb):
    def __init__(self, check=None, invitation=None):
        super().__init__()
        self.check, self.invitation = check, invitation

    def rpc(self, name, args):
        if name == "ordelo_wa_profile_check_claim":
            self.requests.append((name, args))
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.check))
        if name == "ordelo_wa_redeem_invitation":
            self.requests.append((name, args))
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.invitation))
        return super().rpc(name, args)


def recorded(snapshot) -> list[str]:
    return [msg.content for msg in snapshot["messages"] if isinstance(msg, SystemMessage)]


@pytest.mark.parametrize("check, expected", [
    (True, None),
    ({"result": "claimed"}, None),
    ({"result": "limited"}, messages.TOKEN_LIMITED),
    (False, messages.TOKEN_INVALID),
    ({"result": "invalid"}, messages.TOKEN_INVALID),
])
async def test_saved_details_token_sends_one_plain_outcome_without_the_model(check, expected):
    db, model = RedeemDb(check=check), FakeModel()
    app, wa = build(db=db, model=model)
    await deliver(app, wa, f"Use my Ordelo saved details ORDELO-ME-{TOKEN}")
    assert model.inputs == []
    sent, = wa.sent
    assert set(sent) == {"to", "text"}  # plain text: no Open menu, no Find order
    (name, args), = [request for request in db.requests if request[0] == "ordelo_wa_profile_check_claim"]
    assert args["p_token_hash"] == hashlib.sha256(TOKEN.encode()).hexdigest() and args["p_sender"] == PHONE
    snapshot = await state(app)
    assert snapshot["welcomed"]
    assert not any(getattr(msg, "id", None) == WELCOME_SEED for msg in snapshot["messages"])
    assert TOKEN not in str(snapshot)
    if expected is None:
        code = sent["text"].split("code is ")[1][:6]
        assert sent["text"] == CODE.format(code=code)
        assert args["p_code_hash"] == hashlib.sha256(code.encode()).hexdigest()
        assert code not in str(snapshot)  # one-use codes never enter graph state (ADR 0029 decision 6)
        assert recorded(snapshot)[-1].startswith("Already sent to the customer: a code")
    else:
        assert sent["text"] == expected
        assert recorded(snapshot)[-1] == f"Already sent to the customer: {expected}"


async def test_malformed_token_is_invalid_without_an_rpc_or_model():
    db, model = RedeemDb(), FakeModel()
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "Use my Ordelo saved details ORDELO-ME-short")
    assert model.inputs == [] and wa.sent == [{"to": PHONE, "text": messages.TOKEN_INVALID}]
    assert not db.requests


async def test_return_token_refused_is_invalid():
    model = FakeModel()
    app, wa = build(model=model)
    runner(app).services.profile_return = SimpleNamespace(claim=AsyncMock(return_value=None))
    await deliver(app, wa, f"Review my Ordelo saved delivery details ORDELO-RETURN-{TOKEN}")
    assert model.inputs == [] and wa.sent == [{"to": PHONE, "text": messages.TOKEN_INVALID}]


async def test_invitation_links_order_and_replies_once_without_open_menu():
    db, model = RedeemDb(invitation={"order_number": ORDER, "state": "preparing"}), FakeModel()
    app, wa = build(db=db, model=model)
    await deliver(app, wa, f"Get updates ORDELO-INV-{TOKEN}")
    assert model.inputs == []
    sent, = wa.sent
    assert sent["text"].startswith("Order updates are now on in this chat.")
    assert [button.title for button in sent["buttons"]] == ["Check status"]  # in progress: never Open menu
    snapshot = await state(app)
    assert snapshot["welcomed"] and snapshot["retain_thread"] and ORDER in snapshot["linked_orders"]
    assert recorded(snapshot)[-1] == f"Already sent to the customer: {sent['text']}"


async def test_token_turn_drops_a_pending_welcome_seed():
    db = RedeemDb(check=False)
    app, wa = build(db=db, model=FakeModel(RuntimeError("offline")))
    await deliver(app, wa, "Hello")  # model outage: the seed stays and the chat is still unwelcomed
    assert any(getattr(msg, "id", None) == WELCOME_SEED for msg in (await state(app))["messages"])
    await deliver(app, wa, f"ORDELO-ME-{TOKEN}", mid="w2")
    snapshot = await state(app)
    assert snapshot["welcomed"]
    assert not any(getattr(msg, "id", None) == WELCOME_SEED for msg in snapshot["messages"])
    assert wa.sent == [{"to": PHONE, "text": messages.TOKEN_INVALID}]


async def test_order_finder_is_not_a_model_tool():
    model = FakeModel(call("send_welcome_message"))
    app, wa = build(model=model)
    await deliver(app, wa, "Hi")
    assert model.tools and "send_order_finder" not in model.tools


async def test_no_access_status_reply_carries_find_order_instead_of_open_menu():
    db = ClaimDb()  # no linked orders: ordelo_wa_status returns nothing
    model = FakeModel(call("send_welcome_message"), call("order_status"),
                      call("send_options", text="I can't see that order here."))
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "Hi")
    await deliver(app, wa, "Where is my order?", mid="w2")
    assert wa.sent[-1] == {"to": PHONE, "text": "I can't see that order here.", "url": FINDER, "button": "Find order"}
    assert "send_order_finder" not in str(model.inputs[-1][0].content)


async def test_finder_flag_lasts_one_turn():
    db = ClaimDb()
    model = FakeModel(call("send_welcome_message"), call("order_status"), call("send_options", text="Not here."),
                      call("send_options", text="We cover Bromley."))
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "Hi")
    await deliver(app, wa, "Where is my order?", mid="w2")
    await deliver(app, wa, "Do you cover Bromley?", mid="w3")
    assert wa.sent[-1]["text"] == "We cover Bromley."
    assert [button.title for button in wa.sent[-1]["buttons"]] == ["Open menu"]


async def test_no_access_check_status_button_sends_the_finder_card():
    db, model = ClaimDb(), FakeModel(call("send_welcome_message"))
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "Hi")
    data = CallbackButtonData(action="/OrdeloOption", label="Check status").model_dump_json()
    update = SimpleNamespace(id="tap", from_user=SimpleNamespace(wa_id=PHONE, name="Priya"), data=data,
                             reply_to_message=SimpleNamespace(message_id="wamid.sent1"))
    await app.state.ordelo_wa_runtime.inbound.callback(wa, update)
    assert wa.sent[-1] == {"to": PHONE, "text": NO_ACCESS, "url": FINDER, "button": "Find order"}
    assert len(model.inputs) == 1


async def test_opt_out_sent_with_a_token_still_reaches_confirm_stop():
    db, model = RedeemDb(check=False), FakeModel(call("confirm_stop", scope="order"))
    app, wa = build(db=db, model=model)
    await deliver(app, wa, f"Stop my updates ORDELO-ME-{TOKEN}")
    assert wa.sent[0] == {"to": PHONE, "text": messages.TOKEN_INVALID}
    assert [button.title for button in wa.sent[1]["buttons"]] == ["Yes", "No"] and len(wa.sent) == 2
    assert len(model.inputs) == 1
