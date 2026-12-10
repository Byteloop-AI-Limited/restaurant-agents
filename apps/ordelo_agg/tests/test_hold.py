"""Exercise PyWA filters and dispatch priorities on the registered peer handlers."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from loguru import logger
from pywa.handlers import CallbackButtonHandler, CallbackSelectionHandler, MessageHandler

from ordelo_wa_agent.messages import HOLD_NO_LINK, HOLD_WELCOME
from ordelo_wa_agent import settings as peer_settings
from ordelo_wa_agent.settings import HOLD_ENV
from ordelo_wa_agent.storefront import CONFIG_KEY, IMAGE_KEY, OVERWATCH_KEY

from test_app import BASE, PHONE, FakeConfigDb, FakeModel, FakeThreads, build, call, values

CARD = {
    "to": PHONE, "text": HOLD_WELCOME.format(name="Priya"), "button": "Open menu", "url": f"{BASE}/town/orpington?via=wa",
}


def build_held(**kwargs):
    return build(**{HOLD_ENV: "on"}, **kwargs)


async def dispatch(wa, handler_type=MessageHandler, *, mid="wamid.prelaunch", **fields):
    values = {
        "id": mid, "from_user": SimpleNamespace(wa_id=PHONE, name="Priya"),
        "metadata": SimpleNamespace(phone_number_id="1001"), "text": "Hi",
    }
    update = SimpleNamespace(**(values | fields))
    handlers = (handler for handler in wa.handlers if type(handler) is handler_type)
    for handler in sorted(handlers, key=lambda handler: -handler._priority):
        if await handler.ahandle(wa, update):
            return
    pytest.fail(f"No PyWA handler matched {handler_type.__name__}")


@pytest.mark.parametrize(("handler_type", "fields"), [
    (MessageHandler, {}),
    (MessageHandler, {"text": "/reset"}),
    (MessageHandler, {"text": "STOP"}),
    (MessageHandler, {"text": None, "location": SimpleNamespace(latitude=51.37, longitude=0.1)}),
    (CallbackButtonHandler, {"data": '{"action":"/OrdeloOption","label":"Check status"}'}),
    (CallbackSelectionHandler, {"data": '{"action":"/OrdeloOption","label":"Check status"}'}),
])
async def test_public_update_gets_the_prelaunch_card_without_a_graph_turn(handler_type, fields):
    threads, model = FakeThreads(), FakeModel()
    _, wa = build_held(threads=threads, model=model)
    await dispatch(wa, handler_type, **fields)
    assert wa.sent == [CARD]
    assert not threads.ids and not model.inputs


@pytest.mark.parametrize("name", [None, "  ", "Call +447700900123"])
async def test_hold_greeting_falls_back_without_a_usable_display_name(name):
    _, wa = build_held()
    await dispatch(wa, from_user=SimpleNamespace(wa_id=PHONE, name=name))
    assert wa.sent[0]["text"].startswith("Hi there, and welcome to Ordelo!")
    assert wa.sent[0]["url"] == CARD["url"]


async def test_overwatch_runs_the_normal_conversation():
    db = FakeConfigDb({CONFIG_KEY: BASE, OVERWATCH_KEY: f"+{PHONE}, 447700900555"})
    threads, model = FakeThreads(), FakeModel(call("send_welcome_message"))
    _, wa = build_held(db=db, threads=threads, model=model)
    await dispatch(wa)
    assert await threads.current(PHONE)
    assert len(model.inputs) == 1
    assert all(reply["text"] != CARD["text"] for reply in wa.sent)


async def test_overwatch_read_failure_keeps_guard_on_without_logging_details():
    class UnavailableRows(dict):
        def get(self, requested):
            if requested == OVERWATCH_KEY:
                raise RuntimeError(f"{PHONE} {BASE} wamid.prelaunch")
            return super().get(requested)

    db = FakeConfigDb(UnavailableRows({CONFIG_KEY: BASE, OVERWATCH_KEY: f"+{PHONE}"}))
    _, wa = build_held(db=db)
    logs = []
    sink = logger.add(lambda message: logs.append(message.record["message"]))
    try:
        await dispatch(wa)
    finally:
        logger.remove(sink)
    assert wa.sent == [CARD]
    assert any("result=card" in line for line in logs)
    assert not any(value in line for line in logs for value in (PHONE, BASE, "wamid.prelaunch"))


async def test_rate_limit_and_webhook_deduplication_are_independent():
    now = datetime(2026, 12, 10, tzinfo=UTC)
    _, wa = build_held(clock=lambda: now)
    await dispatch(wa)
    await dispatch(wa, mid="wamid.second")
    assert wa.sent == [CARD]

    now += timedelta(minutes=10)
    await dispatch(wa)
    await dispatch(wa, mid="wamid.second")
    assert wa.sent == [CARD]
    await dispatch(wa, mid="wamid.third")
    assert wa.sent == [CARD, CARD]


@pytest.mark.parametrize("base", [None, "http://ordelo.example.test"])
async def test_missing_or_invalid_storefront_sends_a_text_only_welcome(base):
    _, wa = build_held(db=FakeConfigDb({CONFIG_KEY: base}))
    await dispatch(wa)
    assert wa.sent == [{"to": PHONE, "text": HOLD_NO_LINK.format(name="Priya")}]


async def test_configured_image_is_used_for_the_card():
    image = f"{BASE}/menu.png"
    _, wa = build_held(db=FakeConfigDb({CONFIG_KEY: BASE, IMAGE_KEY: image}))
    await dispatch(wa)
    assert wa.sent == [{**CARD, "image": image}]


async def test_wrong_inbox_does_not_reply_or_consume_the_message_id():
    _, wa = build_held()
    await dispatch(wa, metadata=SimpleNamespace(phone_number_id="1002"))
    assert not wa.sent
    await dispatch(wa)
    assert wa.sent == [CARD]


@pytest.mark.parametrize("settings", [{}, {HOLD_ENV: "off"}])
async def test_hold_off_routes_public_messages_to_the_assistant(settings):
    db = FakeConfigDb()
    threads, model = FakeThreads(), FakeModel(call("send_welcome_message"))
    _, wa = build(db=db, threads=threads, model=model, **settings)
    await dispatch(wa)
    assert len(wa.handlers) == 4
    assert await threads.current(PHONE)
    assert len(model.inputs) == 1
    assert OVERWATCH_KEY not in db.reads
    assert all(reply["text"] != CARD["text"] for reply in wa.sent)


def test_invalid_hold_value_fails_startup():
    with pytest.raises(ValueError, match=f"{HOLD_ENV} must be on or off"):
        build(**{HOLD_ENV: "typo"})


def test_startup_loads_hold_from_the_process_environment(monkeypatch):
    from restaurant_agent_runtime.utils import aws_setting

    monkeypatch.setattr(aws_setting, "get_agent_env", lambda **_: values(1001))
    monkeypatch.setattr(peer_settings, "_pg", lambda _: SimpleNamespace(client=FakeConfigDb()))
    monkeypatch.setenv(HOLD_ENV, "on")
    assert peer_settings.load_settings().hold_enabled
    monkeypatch.setenv(HOLD_ENV, "off")
    assert not peer_settings.load_settings().hold_enabled
    monkeypatch.delenv(HOLD_ENV)
    assert not peer_settings.load_settings().hold_enabled
