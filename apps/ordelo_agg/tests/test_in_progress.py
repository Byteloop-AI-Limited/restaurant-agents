"""While an order is in progress (retain_thread): no menu on any entry path, Track order on status replies."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ordelo_wa_agent import messages
from ordelo_wa_agent.graph import PROMPT, RunContext, order_record

from test_app import BASE, PHONE, FakeModel, build, call, deliver, runner
from test_conversation import ORDER, ClaimDb, event, state, wake

PAGE = f"{BASE}/town/orpington/orders/{ORDER}"
DELIVERY_REFUSAL = messages.ORDER_IN_PROGRESS.format(mode="delivery")
MENU_RPCS = ("ordelo_wa_entry_create", "ordelo_wa_hint_create", "ordelo_wa_profile_town")
EVENT_UPDATE = "The restaurant is preparing your food."


def test_released_order_is_not_in_progress_even_with_old_retention_flag():
    from ordelo_wa_agent.graph import in_progress

    order = order_record(ORDER, {"state": "preparing", "collection": True}, released=True)
    assert not in_progress({"retain_thread": True, "linked_orders": {ORDER: order}})


def test_refusal_reuses_the_sfcs_copy():
    from restaurant_agent_runtime.rest_agent.specialist_lifecycle import retained_completion_first_message

    assert messages.ORDER_IN_PROGRESS.format(mode="collection") == retained_completion_first_message(
        {"active_agent": "takeaway_agent"})
    assert DELIVERY_REFUSAL == retained_completion_first_message({"active_agent": "delivery_agent"})


async def open_order(*replies, town=None, name="preparing", tap_open=True):
    """A welcomed chat with an Open menu card (tapped into a location card by default), then an order in progress.
    The due order event is an agent run (P2), so it consumes one model reply: an update_customer call."""
    db = ClaimDb()
    model = FakeModel(call("send_welcome_message"), call("update_customer", message=EVENT_UPDATE), *replies)
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "Hi")
    welcome = wa.sent[-1]
    inbound = app.state.ordelo_wa_runtime.inbound
    location_card = None
    if tap_open:
        await inbound.callback(wa, tap_update(welcome, "open", "Open menu"))
        location_card = wa.sent[-1]
        assert [button.title for button in location_card["buttons"]] == ["Share location", "Browse towns"]
    ticket = event(db, await runner(app).threads.current(PHONE), 1, update_due=True, name=name)
    if town:
        db.claims[ticket]["town"] = town
    wake(app, ticket)
    assert (await state(app))["retain_thread"] is True
    before = len(wa.sent)
    db.requests.clear()
    return SimpleNamespace(app=app, wa=wa, db=db, model=model, welcome=welcome, location_card=location_card,
                           inbound=inbound, before=before)


def tap_update(card, mid, title):
    button = next(button for button in card["buttons"] if button.title == title)
    return SimpleNamespace(id=mid, from_user=SimpleNamespace(wa_id=PHONE), data=button.callback_data,
                           reply_to_message=SimpleNamespace(message_id=card["_id"]))


def assert_refused(o, refusal=DELIVERY_REFUSAL):
    sent = o.wa.sent[o.before:]
    assert [message["text"] for message in sent] == [refusal]
    assert not any(message.get("button") == "Open menu" for message in sent)
    assert [button.title for button in sent[0]["buttons"]] == ["Check status"]
    assert not [name for name, _ in o.db.requests if name in MENU_RPCS]


@pytest.fixture(autouse=True)
def record_message_ids(monkeypatch):
    from test_app import FakeWa

    original = FakeWa.send_message

    async def send_message(self, **kwargs):
        result = await original(self, **kwargs)
        self.sent[-1]["_id"] = result.id
        return result

    monkeypatch.setattr(FakeWa, "send_message", send_message)
    monkeypatch.setattr(FakeWa, "request_location",
                        AsyncMock(side_effect=AssertionError("no location request while in progress")), raising=False)


async def test_menu_tool_is_refused():
    o = await open_order(call("send_menu_link", town="orpington"))
    await deliver(o.app, o.wa, "Can I order something else?", mid="w2")
    assert_refused(o)


async def test_typed_open_menu_and_browse_towns_are_refused():
    o = await open_order()
    await deliver(o.app, o.wa, "Open menu", mid="w2")
    assert_refused(o)
    o.before = len(o.wa.sent)
    await deliver(o.app, o.wa, "Browse towns", mid="w3")
    assert_refused(o)


async def test_bare_postcode_is_refused_without_a_hint():
    o = await open_order()
    await deliver(o.app, o.wa, "BR6 0AB", mid="w2")
    assert_refused(o)
    assert "shopping_hint" not in await state(o.app)


async def test_location_pin_is_refused_without_geocoding():
    o = await open_order()
    locate = AsyncMock(return_value="BR6 0AB")
    runner(o.app).services.links.locate = locate
    await deliver(o.app, o.wa, "", mid="w2", location=SimpleNamespace(latitude=51.37, longitude=0.09))
    assert_refused(o)
    locate.assert_not_awaited()


async def test_open_menu_card_issued_before_the_order_is_refused():
    o = await open_order(tap_open=False)
    await o.inbound.callback(o.wa, tap_update(o.welcome, "open", "Open menu"))
    assert_refused(o)


async def test_old_location_card_browse_towns_is_refused():
    o = await open_order()
    await o.inbound.callback(o.wa, tap_update(o.location_card, "browse", "Browse towns"))
    assert_refused(o)


async def test_old_location_card_share_location_is_refused():
    o = await open_order()
    await o.inbound.callback(o.wa, tap_update(o.location_card, "share", "Share location"))
    assert_refused(o)


async def test_welcome_with_open_menu_is_refused_for_a_collection_order():
    db = ClaimDb()
    model = FakeModel(call("send_welcome_message", open_menu=True))
    app, wa = build(db=db, model=model)
    graph = runner(app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    orders = {ORDER: order_record(ORDER, {"state": "preparing", "collection": True})}
    await graph.run(RunContext(PHONE, thread), persist_only=True,
                    state_update_dict={"retain_thread": True, "linked_orders": orders})
    await deliver(app, wa, "Show me the menu")
    sent, = wa.sent
    assert sent["text"].startswith("Hi, Priya! I’m Ordelo’s AI assistant")
    assert "You can ask me how your order is getting on." in sent["text"]
    assert "Tap Open menu" not in sent["text"]
    assert sent["text"].endswith(messages.ORDER_IN_PROGRESS.format(mode="collection"))
    assert [button.title for button in sent["buttons"]] == ["Check status"]
    assert not [name for name, _ in db.requests if name in MENU_RPCS]


async def test_text_reply_in_progress_never_sends_open_menu():
    o = await open_order(call("send_options", text="Sure.", options=["Open menu"]), call("send_options", text="Ok."))
    await deliver(o.app, o.wa, "Thanks", mid="w2")
    await deliver(o.app, o.wa, "Great", mid="w3")
    for sent in o.wa.sent[o.before:]:
        assert [button.title for button in sent["buttons"]] == ["Check status"]


async def test_order_page_makes_replies_track_order_cards():
    o = await open_order(call("send_options", text="It's being prepared.", options=["Check status"]), town="orpington")
    update = o.wa.sent[o.before - 1]
    # Q6: an update is plain threaded text written by the model; Track order and STOP are only on the payment receipt.
    assert update["text"] == EVENT_UPDATE and "url" not in update and "buttons" not in update
    assert "STOP" not in update["text"]
    assert (await state(o.app))["order_pages"] == {ORDER: PAGE}
    await deliver(o.app, o.wa, "Any news?", mid="w2")
    reply = o.wa.sent[-1]
    assert (reply["text"], reply["url"], reply["button"]) == ("It's being prepared.", PAGE, "Track order")
    await deliver(o.app, o.wa, "Open menu", mid="w3")
    refusal = o.wa.sent[-1]
    assert (refusal["text"], refusal["url"], refusal["button"]) == (DELIVERY_REFUSAL, PAGE, "Track order")


async def test_check_status_tap_is_a_model_status_reply():
    from ordelo_wa_agent.graph import button_payload

    o = await open_order(call("order_status", all_orders=True),
                         call("send_options", text="The order is preparing."), town="orpington")
    o.db.status = [{"order_number": ORDER, "state": "preparing", "collection": False, "pickup": "18:40"}]
    update = SimpleNamespace(id="check", from_user=SimpleNamespace(wa_id=PHONE),
                             data=button_payload("/OrdeloOption", label="Check status"), reply_to_message=None)
    await o.inbound.callback(o.wa, update)
    sent, = o.wa.sent[o.before:]
    sent.pop("_id", None)
    assert sent == {"to": PHONE, "text": "The order is preparing."}


async def test_terminal_order_releases_the_guard():
    o = await open_order(call("send_menu_link"))
    wake(o.app, event(o.db, await runner(o.app).threads.current(PHONE), 2, name="delivered"))
    await deliver(o.app, o.wa, "Another order please", mid="w2")
    assert [button.title for button in o.wa.sent[-1]["buttons"]] == ["Share location", "Browse towns"]


def test_prompt_carries_the_style_and_in_progress_rules():
    assert "While an order is open, never send a menu link or start, switch, copy or transfer an order" in PROMPT
    for rule in ("warm, concise British English", "Never describe internals",
                 "I don't have an arrival time yet.", "Never mention riders or delivery for collection orders"):
        assert rule in PROMPT, rule
    assert "Say when an arrival estimate is unavailable" not in PROMPT


def test_customer_copy_never_mentions_stop():
    from ordelo_wa_agent import messages, progress

    assert "STOP" not in progress.PRIVATE_LINK.format(order="ORD-1")
    assert "Anyone with this link" in progress.PRIVATE_LINK
    assert "STOP" not in messages.WELCOME_UPDATES
    assert not hasattr(messages, "UPDATES_NOTE") and not hasattr(progress, "STOP_LINE")
