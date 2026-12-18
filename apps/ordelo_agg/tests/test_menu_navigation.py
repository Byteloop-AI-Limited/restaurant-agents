"""Exercise Meta webhook parsing, named destinations, timed choices and scoped order follow-ups offline."""

import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from pywa_async.api import GraphAPIAsync

from ordelo_wa_agent import messages
from ordelo_wa_agent.discovery import CatalogueTown, MenuTownResult
from ordelo_wa_agent.graph import RunContext, button_payload
from ordelo_wa_agent.menu_navigation import MenuCallback, token_hash
from ordelo_wa_agent.settings import HOLD_ENV

from test_app import BASE, PHONE, FakeConfigDb, FakeModel, build, call, runner
from test_conversation import ORDER, OTHER, ClaimDb, event, state

NOW = datetime(2026, 12, 8, 0, 42, tzinfo=UTC)
TOWN = CatalogueTown(town_slug="orpington", display_name="Orpington")
COLLECTION = "STRK-BCDE-21"


@pytest.fixture
def peer(monkeypatch):
    sends = []

    async def outbound(_api, sender, to, typ, msg, **_):
        assert sender == "1001"
        message_id = f"wamid.out{len(sends) + 1}"
        sends.append(SimpleNamespace(id=message_id, to=to, type=typ, body=msg))
        return {"messaging_product": "whatsapp", "contacts": [{"input": to, "wa_id": to}],
                "messages": [{"id": message_id}]}

    monkeypatch.setattr(GraphAPIAsync, "send_message", outbound)

    def make(*replies, db=None, discovery=None, hold="off"):
        db = db or ClaimDb()
        clock_reads = []
        instant = [NOW]

        def clock():
            clock_reads.append(instant[0])
            return instant[0]

        if discovery is None:
            discovery = SimpleNamespace(shopping_town=AsyncMock(return_value=None))
        if not hasattr(discovery, "resolve_menu_town"):
            discovery.resolve_menu_town = AsyncMock(return_value=MenuTownResult(status="matched", town=TOWN))
        model = FakeModel(*replies)
        app, wa = build(db=db, model=model, discovery=discovery, clock=clock,
                        wa_factory=lambda settings, app: settings.waba.create_async_client(server=app),
                        **{HOLD_ENV: hold})
        return SimpleNamespace(
            app=app, wa=wa, sends=sends, model=model, now=instant, clock_reads=clock_reads, db=db,
        )

    return make


async def post(peer, mid, kind="text", *, body="Hi", ref=None, sender=PHONE, inbox="1001",
               name="Test Customer"):
    message = {"from": sender, "id": mid, "timestamp": str(int(peer.now[0].timestamp())), "type": kind}
    if kind == "text":
        message["text"] = {"body": body}
    elif kind == "interactive":
        message[kind] = {"type": "button_reply", "button_reply": {"id": body, "title": "Choice"}}
    else:
        message[kind] = body
    if ref:
        message["context"] = {"from": inbox, "id": ref}
    value = {"metadata": {"display_phone_number": "441111111111", "phone_number_id": inbox},
             "contacts": [{"wa_id": sender, "profile": {"name": name}}], "messages": [message]}
    payload = {"object": "whatsapp_business_account", "entry": [
        {"id": "test-account", "changes": [{"field": "messages", "value": value}]},
    ]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=peer.app), base_url="http://test") as client:
        response = await client.post(peer.wa._webhook_endpoint, json=payload,
                                     headers={"X-Hub-Signature-256": "sha256=test"})
    assert response.status_code == 200


def choices(message):
    return {button["reply"]["title"]: button["reply"]["id"] for button in message.body["action"]["buttons"]}


def card_url(message):
    return message.body["action"]["parameters"]["url"]


async def test_public_message_returns_the_launch_cta_through_the_meta_webhook(peer):
    p = peer(hold="on")
    await post(p, "launch-hello")

    welcome, = p.sends
    assert welcome.body["type"] == "cta_url"
    assert welcome.body["action"]["parameters"]["display_text"] == "Open menu"
    assert card_url(welcome) == f"{BASE}/town/orpington?via=wa"
    assert welcome.body["body"]["text"] == messages.HOLD_WELCOME.format(name="Test Customer")
    assert welcome.body["body"]["text"].startswith("Hi Test Customer, and welcome to Ordelo!")
    assert await runner(p.app).threads.current(PHONE) is None
    assert not p.model.inputs
    assert p.db.hold_records == [{"p_campaign_key": "pre-launch-interactions", "p_sender_phone": PHONE,
                                  "p_wa_name": "Test Customer"}]


async def test_hold_records_messages_even_when_reply_is_rate_limited(peer):
    p = peer(hold="on")
    await post(p, "callback", "interactive", body="check-status", ref="previous-card",
               sender="447700900876")
    await post(p, "wrong-inbox", inbox="1002")
    assert not hasattr(p.db, "hold_records")
    assert len(p.sends) == 1  # the button still gets the card

    await post(p, "first", name="Call +447700900123")
    await post(p, "first", name="Call +447700900123")
    await post(p, "second", name="  Priya  ")
    assert [record["p_wa_name"] for record in p.db.hold_records] == [None, "Priya"]
    assert len(p.sends) == 2  # the second message is recorded without another card


async def test_hold_still_sends_when_recording_fails(peer):
    class FailingRecorderDb(FakeConfigDb):
        def rpc(self, name, args):
            assert name == "ordelo_wa_hold_interaction_record"
            raise TimeoutError

    p = peer(hold="on", db=FailingRecorderDb())
    await post(p, "rpc-error")
    assert card_url(p.sends[0]) == f"{BASE}/town/orpington?via=wa"


async def legacy_card(p, action, *, context="wamid.old", expired=False):
    callback = MenuCallback.issue(action)
    graph = runner(p.app)
    thread = await graph.threads.current(PHONE)
    key = "menu_open_card" if action == "open_menu" else "menu_location_card"
    await graph.run(RunContext(PHONE, thread), persist_only=True, state_update_dict={key: {
        "context": context, "expires": p.now[0].timestamp() + (-1 if expired else 600),
        "tokens": {action: token_hash(callback.token).hex()},
    }})
    return callback.model_dump_json(), context


async def test_welcome_sends_attributed_url_then_native_location_and_accepts_quoted_pin(peer):
    p = peer(call("send_welcome_message"), call("send_menu_link", answer="Browse restaurants in Orpington."))
    await post(p, "hello")
    menu, request = p.sends
    assert menu.body["type"] == "cta_url"
    assert menu.body["action"]["parameters"]["display_text"] == "Open Menu"
    assert menu.body["body"]["text"] == (
        "Hi Test! I’m Ordelo’s AI assistant. Looking for food nearby? Type your postcode or tap Open Menu to browse by town."
    )
    assert request.body["type"] == "location_request_message"
    assert request.body["action"] == {"name": "send_location"}
    assert request.body["body"]["text"] == "Or tap Send location to share a pin."
    expected = f"{BASE}/town?via=wa&browse=towns&entry="
    assert card_url(menu).startswith(expected)
    token = card_url(menu).removeprefix(expected)
    assert p.db.entries == [{"p_token_hash": hashlib.sha256(token.encode()).hexdigest(), "p_destination": PHONE}]
    assert not hasattr(p.db, "profile_reads")
    assert not hasattr(p.db, "hints")
    assert (await state(p.app))["location_request"]["context"] == request.id
    runner(p.app).services.links.locate = AsyncMock(return_value=None)
    coords = {"latitude": 51.37, "longitude": 0.09}
    await post(p, "wrong", "location", body=coords, ref=menu.id)
    assert len(p.sends) == 2
    await post(p, "reply", "location", body=coords, ref=request.id)
    await post(p, "replay", "location", body=coords, ref=request.id)
    assert len(p.sends) == 3
    assert card_url(p.sends[-1]).startswith(f"{BASE}/town/orpington?via=wa")


@pytest.mark.parametrize("failed_type", ["location_request_message", "cta_url"])
async def test_failed_welcome_send_preserves_the_other_choice(peer, monkeypatch, failed_type):
    original = GraphAPIAsync.send_message

    async def send(api, sender, to, typ, msg, **kwargs):
        if msg.get("type") == failed_type:
            raise TimeoutError
        return await original(api, sender, to, typ, msg, **kwargs)

    monkeypatch.setattr(GraphAPIAsync, "send_message", send)
    p = peer(call("send_welcome_message"))
    await post(p, "hello")
    sent, = p.sends
    snapshot = await state(p.app)
    assert snapshot["welcomed"]
    if failed_type == "cta_url":
        assert sent.body["type"] == "location_request_message"
        assert snapshot["location_request"]["context"] == sent.id
    else:
        assert sent.body["type"] == "cta_url"
        assert "location_request" not in snapshot


@pytest.mark.parametrize("action", ["open_menu", "browse_towns", "share_location"])
async def test_old_callback_still_validates_context_and_is_one_use(peer, action):
    p = peer(call("send_welcome_message"), call("send_options", text="Here you go."))
    await post(p, "hello")
    callback, ref = await legacy_card(p, action)
    await post(p, "wrong-inbox", "interactive", body=callback, ref=ref, inbox="1010")
    await post(p, "wrong-sender", "interactive", body=callback, ref=ref, sender=OTHER)
    await post(p, "wrong-context", "interactive", body=callback, ref="unrelated")
    assert len(p.sends) == 2
    await post(p, "selected", "interactive", body=callback, ref=ref)
    await post(p, "selected", "interactive", body=callback, ref=ref)
    await post(p, "replayed", "interactive", body=callback, ref=ref)
    assert len(p.model.inputs) == 2 and len(p.sends) == 3
    reply = p.sends[-1]
    assert reply.body["body"]["text"] == "Here you go."
    if action == "share_location":
        assert reply.body["type"] == "location_request_message"
        assert reply.body["action"] == {"name": "send_location"}
    else:
        assert card_url(reply).startswith(f"{BASE}/town?via=wa&browse=towns&entry=")


@pytest.mark.parametrize("reply_kind", ["standalone", "expired_quote", "geocoder_failure", "hint_failure"])
async def test_location_fallback_and_expiry(peer, reply_kind):
    p = peer(call("send_welcome_message"), call("send_options", text="Share your pin."),
             call("send_menu_link", answer="Browse Orpington."))
    await post(p, "hello")
    callback, ref = await legacy_card(p, "share_location")
    await post(p, "share", "interactive", body=callback, ref=ref)
    request = p.sends[-1]
    locate = AsyncMock(return_value="BR6 0AB")
    runner(p.app).services.links.locate = locate
    if reply_kind in {"expired_quote", "standalone"}:
        p.now[0] += timedelta(minutes=11)
    if reply_kind == "geocoder_failure":
        locate.side_effect = TimeoutError()
    if reply_kind == "hint_failure":
        p.db.hint_result = False
    coords = {"latitude": 51.3738463, "longitude": 0.098721}
    await post(p, "wrong-pin", "location", body=coords, ref="unrelated")
    await post(p, "pin", "location", body=coords, ref=None if reply_kind == "standalone" else request.id)
    if reply_kind == "expired_quote":
        locate.assert_not_awaited()
        assert p.sends[-1] is request
    else:
        await post(p, "pin", "location", body=coords, ref=None if reply_kind == "standalone" else request.id)
        locate.assert_awaited_once_with(coords["latitude"], coords["longitude"])
        assert len(p.sends) == 4
        assert card_url(p.sends[-1]).startswith(f"{BASE}/town/orpington?via=wa")
        assert ("&hint=" in card_url(p.sends[-1])) == (reply_kind == "standalone")
        assert "51.3738463" not in str(await state(p.app)) + str(p.model.inputs)


async def test_browse_skips_saved_town_and_postcode_takes_precedence(peer):
    discovery = SimpleNamespace(shopping_town=AsyncMock(return_value=TOWN))
    p = peer(call("send_welcome_message"), call("send_menu_link", answer="Browse Orpington."),
             call("send_options", text="Choose a town."), discovery=discovery)
    p.db.saved_town = "orpington"
    await post(p, "hello")
    await post(p, "postcode", body="BR6 0AB")
    await post(p, "menu-again", body="Open menu")
    assert "/town/orpington?via=wa&hint=" in card_url(p.sends[-2])
    assert "/town?via=wa&browse=towns&entry=" in card_url(p.sends[-1])
    assert not hasattr(p.db, "profile_reads")
    discovery.shopping_town.assert_not_awaited()
    assert len(p.db.hints) == 1


async def test_expired_card_and_thread_rollover_cannot_start_a_location_request(peer):
    p = peer(call("send_welcome_message"), call("send_welcome_message"))
    await post(p, "hello")
    expired, ref = await legacy_card(p, "open_menu", expired=True)
    await post(p, "expired-tap", "interactive", body=expired, ref=ref)
    callback, ref = await legacy_card(p, "share_location")
    await runner(p.app).threads.close(await runner(p.app).threads.current(PHONE))
    await post(p, "new-thread")
    await post(p, "old-tap", "interactive", body=callback, ref=ref)
    assert len(p.sends) == 4


async def test_bound_status_button_and_followup_use_fresh_authorized_order(peer):
    p = peer(call("update_customer", message="The restaurant is preparing your food."),
             call("order_status", order_number=ORDER), call("send_options", text="The order is on its way."),
             call("order_status"), call("send_options", text="Placed four minutes ago."),
             call("order_status", all_orders=True),
             call("send_options", text="Which order?", order_numbers=[ORDER, COLLECTION]),
             call("order_status", order_number=ORDER), call("send_menu_link"))
    graph = runner(p.app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    first_event = event(p.db, thread, 1, update_due=True, started=True, name="preparing")
    await graph.services.progress.order_event(first_event, graph)
    card, = p.sends
    # Q6: the update is plain model-written text; STOP and Track order are only on the payment receipt.
    assert card.body["body"] == "The restaurant is preparing your food."
    assert "Reply STOP to stop updates." not in str(card.body) and "action" not in card.body  # no buttons
    bound = button_payload("/OrdeloCheckStatus", order_number=ORDER)  # still sent by older update cards
    p.db.status = [
        {"order_number": ORDER, "state": "on_its_way", "collection": False,
         "timing": {"placed_at": "2026-12-08T00:38:00Z", "pickup_at": "2026-12-08T01:08:00Z"}},
        {"order_number": COLLECTION, "state": "ready_for_collection", "collection": True},
    ]
    await post(p, "bound", "interactive", body=bound, ref=card.id)
    assert p.sends[-1].body["body"] == "The order is on its way."
    assert (await state(p.app))["selected_order"] == ORDER
    await post(p, "follow-up", body="How long?")
    assert '"elapsed_since_placement_minutes": 4' in str([msg.content for msg in p.model.inputs[-1]])
    assert [args["p_order_number"] for name, args in p.db.requests if name == "ordelo_wa_status"] == [ORDER, ORDER, ORDER]
    assert p.clock_reads == [NOW, NOW]
    await post(p, "legacy", "interactive", body=button_payload("/OrdeloOption", label="Check status"), ref=card.id)
    assert list(choices(p.sends[-1])) == [ORDER, COLLECTION]
    assert (await state(p.app))["selected_order"] is None
    p.db.status.pop(0)
    await post(p, "bound-expired", "interactive", body=bound, ref=card.id)
    assert not (await state(p.app))["retain_thread"]  # the scoped binding has expired


@pytest.mark.parametrize("hour", [0, 1])
async def test_relative_hours_preserve_each_autumn_clock_instant(peer, hour):
    discovery = SimpleNamespace(read=AsyncMock(return_value={"venue_state": "open"}))
    p = peer(call("opening_hours", restaurant="Crispy Dosa", in_minutes=15, mode="collection"),
             call("send_welcome_message", answer="The published hours show it open."), discovery=discovery)
    p.now[0] = datetime(2026, 10, 25, hour, 0, tzinfo=UTC)
    await post(p, "relative", body="Is Crispy Dosa open for collection in 15 minutes?")
    request = discovery.read.await_args.args[0]
    assert request.local_date.isoformat() == "2026-10-25"
    assert request.instant == p.now[0] + timedelta(minutes=15)
    assert request.local_time is None
    assert p.clock_reads == [p.now[0]]


async def test_check_status_gives_the_pickup_eta_without_arrival_add_ons(peer):
    p = peer()
    graph = runner(p.app)
    thread = (await graph.threads.allocate(PHONE, touch=True))["thread_id"]
    ticket = event(p.db, thread, 1, update_due=True, started=True, name="preparing")
    await graph.services.progress.order_event(ticket, graph)
    p.db.status = [{
        "order_number": ORDER, "state": "rider_assigned", "collection": False,
        "timing": {"pickup_at": "2026-12-08T01:08:00Z"},
    }]
    await post(p, "bound-before-pickup", "interactive", ref=p.sends[-1].id,
               body=button_payload("/OrdeloCheckStatus", order_number=ORDER))
    assert p.sends[-1].body["body"] == (
        f"{ORDER} · A rider has been assigned and the restaurant is preparing your food. The rider will collect it from the restaurant at 01:08 UK time.")


@pytest.mark.parametrize("text", ["Post code is br66dn", "BR6 6DN", "My postcode: br66dn!", "Show menus near BR6 6DN"])
async def test_location_answer_uses_model_with_resolved_town(peer, text):
    discovery = SimpleNamespace()
    p = peer(call("send_welcome_message"), call("send_menu_link", town="salisbury", answer="Browse nearby menus."),
             discovery=discovery)
    await post(p, "hello")
    await post(p, "answer", body=text)
    discovery.resolve_menu_town.assert_awaited_once_with(postcode="BR6 6DN", pin=None)
    assert len(p.model.inputs) == 2 and len(p.sends) == 3
    assert '"town": "Orpington"' in p.model.inputs[-1][0].content
    assert "BR6 6DN" not in str(p.model.inputs[-1])
    assert card_url(p.sends[-1]).startswith(f"{BASE}/town/orpington?via=wa&hint=")
    assert p.sends[-1].body["body"]["text"] == "Browse nearby menus."


@pytest.mark.parametrize("status", ["outside_coverage", "unknown_postcode", "unavailable"])
async def test_failed_match_never_uses_old_town(peer, status):
    discovery = SimpleNamespace(resolve_menu_town=AsyncMock(return_value=MenuTownResult(status=status)))
    p = peer(call("send_welcome_message"), call("send_menu_link", answer="You can still browse towns."), discovery=discovery)
    await post(p, "hello")
    await post(p, "answer", body="BR6 6DN")
    assert card_url(p.sends[-1]).startswith(f"{BASE}/town?via=wa&browse=towns&entry=")
    assert status in p.model.inputs[-1][0].content
    assert p.sends[-1].body["body"]["text"] == "You can still browse towns."
    assert not hasattr(p.db, "hints")


@pytest.mark.parametrize("kind,body", [("text", "Post code is br66dn"), ("location", {"latitude": 51.37, "longitude": 0.09})])
async def test_first_location_turn_does_not_ask_for_location_again(peer, kind, body):
    discovery = SimpleNamespace()
    p = peer(call("send_options", text="Browse Orpington."), discovery=discovery)
    runner(p.app).services.links.locate = AsyncMock(return_value=None)
    await post(p, "first", kind, body=body, name="")
    discovery.resolve_menu_town.assert_awaited_once()
    welcome, = p.sends
    assert welcome.body["body"]["text"] == "Hi there! I’m Ordelo’s AI assistant.\n\nBrowse Orpington."
    assert card_url(welcome).startswith(f"{BASE}/town/orpington?via=wa")


async def test_postcode_replaces_pending_quoted_pin(peer):
    discovery = SimpleNamespace()
    p = peer(call("send_welcome_message"), call("send_options", text="Share your pin."),
             call("send_menu_link", answer="Browse Orpington."), discovery=discovery)
    await post(p, "hello")
    callback, ref = await legacy_card(p, "share_location")
    await post(p, "share", "interactive", body=callback, ref=ref)
    request = p.sends[-1]
    await post(p, "answer", body="Post code is br66dn")
    await post(p, "late", "location", body={"latitude": 51.37, "longitude": 0.09}, ref=request.id)
    discovery.resolve_menu_town.assert_awaited_once()
    assert len(p.sends) == 4
