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
from ordelo_wa_agent.graph import button_payload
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


async def tap(peer, mid, card, title, **kwargs):
    await post(peer, mid, "interactive", body=choices(card)[title], ref=card.id, **kwargs)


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


@pytest.mark.parametrize("browse", [True, False])
async def test_real_webhook_choices_and_native_location_correlation(peer, browse):
    p = peer(call("send_welcome_message", answer="Welcome again."))
    await post(p, "hello")
    welcome, = p.sends
    assert list(choices(welcome)) == ["Open menu"]
    assert "STOP" not in welcome.body["body"]["text"]
    assert not hasattr(p.db, "profile_reads")
    await tap(p, "open", welcome, "Open menu")
    location_card = p.sends[-1]
    assert list(choices(location_card)) == ["Share location", "Browse towns"]
    assert p.db.profile_reads == [{"p_sender": PHONE}]
    assert not hasattr(p.db, "entries")

    await tap(p, "wrong-inbox", location_card, "Share location", inbox="1010")
    await tap(p, "different-sender", location_card, "Share location", sender=OTHER)
    await post(p, "wrong-context", "interactive", body=choices(location_card)["Share location"], ref="unrelated")
    assert p.sends == [welcome, location_card]
    selected = "Browse towns" if browse else "Share location"
    await tap(p, "selected", location_card, selected)
    await tap(p, "selected", location_card, selected)
    await tap(p, "replay-with-another-id", location_card, selected)
    assert len(p.sends) == 3

    if browse:
        menu = p.sends[-1]
        assert card_url(menu).startswith(f"{BASE}/town?via=wa&entry=")
        token = card_url(menu).split("&entry=")[1]
        assert p.db.entries == [{"p_token_hash": hashlib.sha256(token.encode()).hexdigest(), "p_destination": PHONE}]
        assert menu.body["body"]["text"].startswith(messages.MENU)
        assert not hasattr(p.db, "hints")
    else:
        request = p.sends[-1]
        assert request.body["type"] == "location_request_message"
        assert request.body["action"] == {"name": "send_location"}
        assert not hasattr(p.db, "entries")
        locate = AsyncMock(return_value="BR6 0AB")
        runner(p.app).services.links.locate = locate
        coords = {"latitude": 51.3738463, "longitude": 0.098721}
        await post(p, "wrong-pin", "location", body=coords, ref="unrelated")
        assert len(p.sends) == 3
        await post(p, "right-pin", "location", body=coords, ref=request.id)
        await post(p, "right-pin", "location", body=coords, ref=request.id)
        await post(p, "new-id-pin", "location", body=coords, ref=request.id)
        locate.assert_awaited_once_with(coords["latitude"], coords["longitude"])
        assert len(p.sends) == 4
        assert card_url(p.sends[-1]).startswith(f"{BASE}/town/orpington?via=wa&hint=")
        assert "BR6" not in str(p.sends[-1].body)
        assert p.db.hints[0]["p_postcode"] == "BR6 0AB"
        assert "51.3738463" not in str(await state(p.app)) + str(p.model.inputs)
    assert len(p.model.inputs) == 1


@pytest.mark.parametrize("reply_kind", ["no_context", "expired", "geocoder_failure", "hint_failure"])
async def test_location_fallback_and_expiry(peer, reply_kind):
    p = peer(call("send_welcome_message"))
    await post(p, "hello")
    await tap(p, "open", p.sends[-1], "Open menu")
    await tap(p, "share", p.sends[-1], "Share location")
    request = p.sends[-1]
    locate = AsyncMock(return_value="BR6 0AB")
    runner(p.app).services.links.locate = locate
    if reply_kind == "expired":
        p.now[0] += timedelta(minutes=11)
    elif reply_kind == "geocoder_failure":
        locate.side_effect = TimeoutError()
    elif reply_kind == "hint_failure":
        p.db.hint_result = False
    await post(p, "pin", "location", body={"latitude": 51.37, "longitude": 0.09},
               ref=None if reply_kind in {"expired", "no_context"} else request.id)
    if reply_kind == "expired":
        locate.assert_not_awaited()
        assert p.sends[-1] is request
        await post(p, "alternative", body="Browse towns")
        assert card_url(p.sends[-1]).startswith(f"{BASE}/town?via=wa&entry=")
    elif reply_kind == "no_context":
        locate.assert_awaited_once()
        assert "&hint=" in card_url(p.sends[-1])
    else:
        locate.assert_awaited_once()
        assert "&hint=" not in card_url(p.sends[-1])
        assert card_url(p.sends[-1]).startswith(f"{BASE}/town/orpington?via=wa")


async def test_saved_location_only_on_menu_and_explicit_postcode_takes_precedence(peer):
    discovery = SimpleNamespace(
        read=AsyncMock(return_value={"open_at": "17:30"}),
        shopping_town=AsyncMock(return_value=TOWN),
    )
    p = peer(call("opening_hours", restaurant="Crispy Dosa", local_date="tomorrow"),
             call("send_welcome_message", answer="Crispy Dosa opens at 5:30 pm tomorrow."),
             call("send_options", text="I can help again."), discovery=discovery)
    p.db.saved_town = "orpington"
    p.db.entry_result = False
    await post(p, "question", body="What time does Crispy Dosa open tomorrow?")
    assert discovery.read.await_args.args[0].local_date.isoformat() == "2026-12-09"
    assert p.clock_reads == [NOW]
    assert all("2026-12-08T00:42:00+00:00" in turn[0].content for turn in p.model.inputs)
    welcome, = p.sends
    assert not hasattr(p.db, "profile_reads")
    await tap(p, "menu", welcome, "Open menu")
    town_card = p.sends[-1]
    assert card_url(town_card) == f"{BASE}/town/orpington?via=wa"
    assert town_card.body["body"]["text"] == "Browse restaurants in Orpington."
    discovery.shopping_town.assert_awaited_once_with("orpington")
    await post(p, "postcode", body="BR6 0AB")
    await post(p, "menu-again", body="Open menu")
    assert card_url(p.sends[-2]) == card_url(p.sends[-1])
    assert "&hint=" in card_url(p.sends[-1])
    assert p.db.profile_reads == [{"p_sender": PHONE}] and len(p.db.hints) == 1
    await post(p, "old-choice", "interactive", body=button_payload("/OrdeloOption", label="Crispy Dosa"), ref="old")
    assert len(p.model.inputs) == 2
    assert len(p.sends) == 4


async def test_expired_card_and_thread_rollover_cannot_start_a_location_request(peer):
    p = peer(call("send_welcome_message"), call("send_welcome_message"))
    await post(p, "hello")
    expired_open = p.sends[-1]
    p.now[0] += timedelta(minutes=11)
    await tap(p, "expired-tap", expired_open, "Open menu")
    assert p.sends[-1] is expired_open
    await post(p, "typed-open", body="Open menu")
    location_card = p.sends[-1]
    await runner(p.app).threads.close(await runner(p.app).threads.current(PHONE))
    await post(p, "new-thread")
    await tap(p, "old-tap", location_card, "Share location")
    assert len(p.sends) == 3
    assert not hasattr(p.db, "entries")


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
async def test_location_answer_bypasses_model(peer, text):
    discovery = SimpleNamespace()
    p = peer(call("send_welcome_message"), discovery=discovery)
    await post(p, "hello")
    await tap(p, "open", p.sends[-1], "Open menu")
    await post(p, "answer", body=text)
    discovery.resolve_menu_town.assert_awaited_once_with(postcode="BR6 6DN", pin=None)
    assert len(p.model.inputs) == 1
    assert card_url(p.sends[-1]).startswith(f"{BASE}/town/orpington?via=wa&hint=")
    assert "Orpington" in p.sends[-1].body["body"]["text"]


@pytest.mark.parametrize("status", ["outside_coverage", "unknown_postcode", "unavailable"])
async def test_failed_match_never_uses_old_town(peer, status):
    discovery = SimpleNamespace(resolve_menu_town=AsyncMock(return_value=MenuTownResult(status=status)))
    p = peer(call("send_welcome_message"), discovery=discovery)
    await post(p, "hello")
    await post(p, "answer", body="BR6 6DN")
    assert card_url(p.sends[-1]).startswith(f"{BASE}/town?via=wa&entry=")
    assert messages.MENU_FAILURES[status] in p.sends[-1].body["body"]["text"]
    assert not hasattr(p.db, "hints")


async def test_first_location_turn_does_not_ask_for_town(peer):
    discovery = SimpleNamespace()
    p = peer(call("send_options", text="Which town?"), discovery=discovery)
    await post(p, "first", body="Post code is br66dn")
    discovery.resolve_menu_town.assert_awaited_once_with(postcode="BR6 6DN", pin=None)
    welcome, = p.sends
    assert "Which town?" not in welcome.body["body"]["text"]
    assert card_url(welcome).startswith(f"{BASE}/town/orpington?via=wa&hint=")


async def test_postcode_replaces_pending_pin_and_expired_hint_keeps_town(peer):
    discovery = SimpleNamespace(shopping_town=AsyncMock(return_value=TOWN))
    p = peer(call("send_welcome_message"), discovery=discovery)
    await post(p, "hello")
    await tap(p, "open", p.sends[-1], "Open menu")
    await tap(p, "share", p.sends[-1], "Share location")
    request = p.sends[-1]
    await post(p, "answer", body="Post code is br66dn")
    await post(p, "late", "location", body={"latitude": 51.37, "longitude": 0.09}, ref=request.id)
    discovery.resolve_menu_town.assert_awaited_once()
    p.now[0] += timedelta(hours=2, minutes=1)
    await post(p, "reopen", body="Open menu")
    assert card_url(p.sends[-1]).startswith(f"{BASE}/town/orpington?via=wa&entry=")
