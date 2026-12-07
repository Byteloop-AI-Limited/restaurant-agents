"""Peer composition and behaviour with fake WhatsApp clients and a fake ordelo_config.

S1 (owner decision, 6 December 2026): a shopping message gets a plain storefront town link with ``via=wa``.
No backend call, no token, nothing about the sender in the link. Also: two peer apps stay isolated,
deterministic routing, duplicate inbound, storefront config failures, and no restaurant runtime involvement.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ordelo_wa_agent import messages
from ordelo_wa_agent import progress as progress_module
from ordelo_wa_agent.app import create_ordelo_wa_app
from ordelo_wa_agent.settings import settings_from_values
from ordelo_wa_agent.storefront import Storefront, shopping_link

PHONE = "447700900123"
BASE = "https://ordelo.example.test"


def values(phone_id: int, **extra) -> dict:
    ns = "ordelo_wa_"
    base = {
        f"{ns}waa_account_id": "acct", f"{ns}waa_business_account_id": "biz", f"{ns}waa_token": f"tok-{phone_id}",
        f"{ns}waa_phone_id": phone_id, f"{ns}waa_callback_url": "https://peer.example.test/", f"{ns}waa_verify_token": "v",
        f"{ns}waa_app_id": "app", f"{ns}waa_app_secret": "secret", f"{ns}waa_private_key_password": "pw",
        "ordelo_wa_towns": "salisbury",
    }
    base.update(extra)
    return base


class FakeConfigDb:
    """ordelo_config read the way Storefront does it: table().select().eq().limit().execute()."""

    def __init__(self, rows=None):
        self.rows = {"RESTAURANT_MENU_APP_URL": BASE + "/"} if rows is None else rows
        self.reads = []

    def rpc(self, name, args):
        if name == "ordelo_wa_entry_create":  # chat-started updates; off unless a test turns it on
            self.entries = getattr(self, "entries", []) + [args]
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=getattr(self, "entry_result", False)))
        if name == "ordelo_wa_hint_create":  # S6: a postcode hint for the storefront link
            self.hints = getattr(self, "hints", []) + [args]
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=getattr(self, "hint_result", True)))
        assert name in ("ordelo_wa_stop", "ordelo_wa_dual_stop")
        assert args == {"p_sender": PHONE}
        self.stops = getattr(self, "stops", []) + [name]
        data = {"result": "stopped", "subscriptions": 0} if name == "ordelo_wa_dual_stop" else None
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=data))

    def table(self, name):
        assert name == "ordelo_config"
        return self

    def select(self, *_):
        return self

    def eq(self, column, value):
        self.key = value
        return self

    def limit(self, _):
        return self

    def execute(self):
        self.reads.append(self.key)
        value = self.rows.get(self.key)
        return SimpleNamespace(data=[{"config_value": value}] if value is not None else [])


def make_settings(v, db=None):
    return settings_from_values(v, database_client=lambda _: db if db is not None else FakeConfigDb())


class FakeWa:
    def __init__(self, name):
        self.name = name
        self.handlers = []
        self.sent = []

    def add_handlers(self, *handlers):
        self.handlers.extend(handlers)

    async def send_message(self, **kwargs):
        self.sent.append(_flatten(kwargs))

    async def send_image(self, **kwargs):
        self.sent.append({**_flatten({k: v for k, v in kwargs.items() if k != "caption"}), "text": kwargs["caption"]})


def _flatten(kwargs):
    """A menu card is recorded as {to, text: body, url, button}; a plain text message stays {to, text}."""
    button = kwargs.pop("buttons", None)
    if isinstance(button, list):  # reply buttons (consent card) are kept as they are
        kwargs["buttons"] = button
    elif button is not None:
        kwargs.update(url=button.url, button=button.title)
    return kwargs


def build(phone_id=1001, db=None, **extra):
    created = {}

    def wa_factory(settings, app):
        created["wa"] = FakeWa(f"inbox-{phone_id}")
        return created["wa"]

    app = create_ordelo_wa_app(settings_loader=lambda: make_settings(values(phone_id, **extra), db), wa_factory=wa_factory)
    return app, created["wa"]


def msg(text, mid="wamid.1", sender=PHONE):
    return SimpleNamespace(id=mid, from_user=SimpleNamespace(wa_id=sender), text=text)


async def deliver(app, wa, text, **kw):
    await app.state.ordelo_wa_runtime.inbound(wa, msg(text, **kw))


def link_text(url):
    return messages.SHOPPING_LINK.format(url=url)


def card(url, body=messages.WELCOME, to=PHONE):
    return {"to": to, "text": body, "url": url, "button": "Open menu"}


SALISBURY = messages.WELCOME_TOWN.format(town="Salisbury")


# --- composition -----------------------------------------------------------------------


def test_two_peer_apps_keep_their_own_clients_and_inboxes():
    a_app, a_wa = build(1001)
    b_app, b_wa = build(2002)
    a_rt, b_rt = a_app.state.ordelo_wa_runtime, b_app.state.ordelo_wa_runtime
    assert a_rt.wa_client is a_wa and b_rt.wa_client is b_wa and a_wa is not b_wa
    assert a_rt.inbound._wa is a_wa and b_rt.inbound._wa is b_wa
    assert (a_rt.settings.inbox, b_rt.settings.inbox) == ("1001", "2002")
    assert len(a_wa.handlers) == 1 and len(b_wa.handlers) == 1
    with TestClient(a_app) as client:
        assert client.get("/identity").json() == {"app": "ORDELO_WA", "waba_namespace": "ordelo_wa"}
        assert client.get("/healthz").json() == {"status": "ok"}
        # No internal routes: the backend never calls the peer in S1.
        assert client.post("/internal/challenge-delivery", content=b"{}").status_code == 404


async def test_a_message_on_one_inbox_only_touches_that_app():
    a_app, a_wa = build(1001)
    b_app, b_wa = build(2002)
    await deliver(a_app, a_wa, "order")
    assert [s["to"] for s in a_wa.sent] == [PHONE] and b_wa.sent == []
    # Same update replayed into the other app's handler with the wrong client is ignored.
    await b_app.state.ordelo_wa_runtime.inbound(a_wa, msg("order", mid="wamid.2"))
    assert b_wa.sent == [] and len(a_wa.sent) == 1


def test_incomplete_namespace_fails_startup():
    bad = values(1001)
    bad.pop("ordelo_wa_waa_token")
    with pytest.raises(Exception):
        make_settings(bad)


def test_peer_imports_no_restaurant_factory_or_app_package():
    import ast

    imported, names = set(), set()
    for path in (Path(__file__).parents[1] / "src/ordelo_wa_agent").rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module or "")
                names.update(alias.name for alias in node.names)
    for module in imported:
        assert not module.startswith(("sfcs_agent", "bnat_agent", "elas_agent")), module
        assert "rest_agent" not in module and "watomation" not in module and ".web" not in module, module
    assert not names & {"create_restaurant_app", "RestaurantIdentity", "RestaurantRuntime", "OperationalLookupCache",
                        "GraphAdapter", "ThreadHandler"}
    # The only shared-runtime pieces the peer uses: WABA settings, the AWS secret loader and the Supabase client.
    assert {m for m in imported if m.startswith("restaurant_agent_runtime")} <= {
        "restaurant_agent_runtime.config.waba_setting", "restaurant_agent_runtime.utils.aws_setting",
        "restaurant_agent_runtime.config.pg_setting", "restaurant_agent_runtime.config.llm_setting"}
    # No outbound HTTP besides WhatsApp, except S6's pin lookup (postcodes.io, owner-approved 7 Dec 2026).
    users = {p.name for p in (Path(__file__).parents[1] / "src/ordelo_wa_agent").rglob("*.py") if "httpx" in p.read_text()}
    assert users <= {"location.py"}, users


def test_default_database_client_uses_the_service_key(monkeypatch):
    from restaurant_agent_runtime.config import pg_setting

    calls = []
    monkeypatch.setattr(pg_setting, "create_client", lambda url, key: calls.append((url, key)) or "client")
    db = {"sbase_ordelo_db_uri": "postgresql://u:p@localhost/db", "sbase_ordelo_vec_db_uri": "postgresql://u:p@localhost/v",
          "sbase_ordelo_rest_url": "https://example.supabase.co", "sbase_ordelo_rest_key": "anon",
          "sbase_ordelo_service_key": "service-key"}
    settings = settings_from_values(values(1001, **db))
    assert settings.database_client == "client" and calls == [("https://example.supabase.co", "service-key")]


# --- inbound routing -----------------------------------------------------------------------


async def test_shopping_message_sends_the_plain_town_link_once_even_when_redelivered():
    app, wa = build()
    await deliver(app, wa, "Food in Salisbury please")
    await deliver(app, wa, "Food in Salisbury please")  # provider redelivery, same id
    assert wa.sent == [card(f"{BASE}/town/salisbury?via=wa", SALISBURY)]


async def test_link_carries_nothing_about_the_sender():
    app, wa = build()
    await deliver(app, wa, "order", sender="447700900999")
    (sent,) = wa.sent
    assert sent["to"] == "447700900999"
    assert "447700900999" not in sent["url"] + sent["text"] and "wamid" not in sent["url"]
    assert sent == card(f"{BASE}/town?via=wa", to="447700900999")


async def test_unknown_town_falls_back_to_the_town_chooser():
    app, wa = build()
    await deliver(app, wa, "food in Narnia")
    assert wa.sent == [card(f"{BASE}/town?via=wa")]


async def test_postcode_text_gets_an_opaque_hint_never_the_postcode_in_the_url():
    import hashlib
    import re

    db = FakeConfigDb()
    app, wa = build(db=db)
    await deliver(app, wa, "food in Narnia SP1 1AA")
    text, url = wa.sent[0]["text"], wa.sent[0]["url"]
    token = re.fullmatch(rf"{re.escape(BASE)}/town\?via=wa&hint=([A-Za-z0-9_-]{{43}})", url)[1]
    assert "SP1" not in url and "We've filled in SP1 1AA" in text
    assert db.hints == [{"p_token_hash": hashlib.sha256(token.encode()).hexdigest(), "p_postcode": "SP1 1AA"}]


async def test_hint_store_failure_falls_back_to_the_plain_link():
    db = FakeConfigDb()
    db.hint_result = False
    app, wa = build(db=db)
    await deliver(app, wa, "order SP1 1AA")
    assert wa.sent == [card(f"{BASE}/town?via=wa")]


@pytest.mark.parametrize("found,expect", [("SP1 1AA", "We've filled in SP1 1AA"), (None, "couldn't find a postcode")])
async def test_location_pin(found, expect):
    db = FakeConfigDb()
    app, wa = build(db=db)
    seen = []

    async def locate(lat, lon):
        seen.append((lat, lon))
        return found

    app.state.ordelo_wa_runtime.inbound._locate = locate
    pin = SimpleNamespace(id="wamid.pin", from_user=SimpleNamespace(wa_id=PHONE), text=None,
                          location=SimpleNamespace(latitude=51.07, longitude=-1.79))
    await app.state.ordelo_wa_runtime.inbound(wa, pin)
    assert seen == [(51.07, -1.79)] and expect in wa.sent[0]["text"]
    assert bool(getattr(db, "hints", [])) is bool(found)


async def test_every_sender_gets_the_same_link_for_the_same_town():
    app, wa = build()
    await deliver(app, wa, "order salisbury", mid="m1", sender="447700900001")
    await deliver(app, wa, "order salisbury", mid="m2", sender="447700900002")
    assert wa.sent[0]["url"] == wa.sent[1]["url"] and wa.sent[0]["text"] == wa.sent[1]["text"]


@pytest.mark.parametrize("text,reply", [
    ("STOP", progress_module.STOP_ALL), ("stop updates", messages.STOPPED), ("ORDELO-INV-abcdefghijklmnop1234 updates", "This update link has expired or already been used. Open your order page for a fresh link."),
    ("thanks", messages.HELP), (None, messages.HELP),
])
async def test_non_shopping_intents_never_read_config(text, reply):
    db = FakeConfigDb()
    app, wa = build(db=db)
    await deliver(app, wa, text)
    assert wa.sent == [{"to": PHONE, "text": reply}] and db.reads == []


# --- storefront base from ordelo_config ------------------------------------------------------


@pytest.mark.parametrize("rows", [{}, {"RESTAURANT_MENU_APP_URL": ""}, {"RESTAURANT_MENU_APP_URL": "http://ordelo.example.test"},
                                  {"RESTAURANT_MENU_APP_URL": "https://ordelo.example.test/?x=1"}])
async def test_missing_or_bad_storefront_url_sends_the_neutral_text_and_is_retried(rows):
    db = FakeConfigDb(rows)
    app, wa = build(db=db)
    await deliver(app, wa, "order", mid="m1")
    await deliver(app, wa, "order", mid="m2")
    assert wa.sent == [{"to": PHONE, "text": messages.ENTRY_UNAVAILABLE}] * 2
    assert db.reads == ["RESTAURANT_MENU_APP_URL"] * 2  # failures are never cached


async def test_storefront_url_is_cached_for_its_ttl():
    db, now = FakeConfigDb(), [0.0]
    storefront = Storefront(db, ttl=300, clock=lambda: now[0])
    assert await storefront.link("salisbury") == f"{BASE}/town/salisbury?via=wa"
    db.rows["RESTAURANT_MENU_APP_URL"] = "https://moved.example.test"
    assert await storefront.link(None) == f"{BASE}/town?via=wa"
    now[0] = 301
    assert await storefront.link(None) == "https://moved.example.test/town?via=wa" and len(db.reads) == 2


def test_town_slug_is_path_escaped():
    assert shopping_link(BASE, "a/b") == f"{BASE}/town/a%2Fb?via=wa"


# --- real pywa ---------------------------------------------------------------------------------


def test_real_pywa_client_composes_offline_with_one_message_handler():
    """Default factory: one server-bound pywa_async client, unsigned updates (ADR-0022), one handler."""
    app = create_ordelo_wa_app(settings_loader=lambda: make_settings(values(1001)))
    runtime = app.state.ordelo_wa_runtime
    from pywa_async import WhatsApp

    assert isinstance(runtime.wa_client, WhatsApp)
    assert runtime.inbound._wa is runtime.wa_client
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200


def _meta_update(text: str, message_id: str) -> bytes:
    import json

    value = {
        "metadata": {"display_phone_number": "441111111111", "phone_number_id": "1001"},
        "contacts": [{"wa_id": PHONE, "profile": {"name": "Test Customer"}}],
        "messages": [{"from": PHONE, "id": message_id, "timestamp": "1700000000", "type": "text", "text": {"body": text}}],
    }
    return json.dumps({"entry": [{"id": "test-account", "changes": [{"field": "messages", "value": value}]}]}).encode()


async def test_real_meta_text_update_reaches_the_handler_once(monkeypatch):
    """A real Meta webhook payload through the real pywa_async client: one reply on the bound client."""
    from unittest.mock import AsyncMock

    from pywa_async import WhatsApp

    send_message = AsyncMock()
    monkeypatch.setattr(WhatsApp, "send_message", send_message)
    app = create_ordelo_wa_app(settings_loader=lambda: make_settings(values(1001)))
    wa = app.state.ordelo_wa_runtime.wa_client
    for _ in range(2):  # Meta redelivers the same message id
        _, status = await wa.webhook_update_handler(update=_meta_update("I'd like to order food in Salisbury", "wamid.real1"))
        assert status == 200
    send_message.assert_awaited_once()
    sent = send_message.await_args.kwargs
    assert sent["to"] == PHONE and sent["text"] == SALISBURY
    assert (sent["buttons"].title, sent["buttons"].url) == ("Open menu", f"{BASE}/town/salisbury?via=wa")


async def test_shopping_link_carries_an_entry_token_for_this_chat():
    import hashlib
    import re

    db = FakeConfigDb()
    db.entry_result = True
    app, wa = build(db=db)
    await deliver(app, wa, "order salisbury")
    text, url = wa.sent[0]["text"], wa.sent[0]["url"]
    token = re.fullmatch(rf"{re.escape(BASE)}/town/salisbury\?via=wa&entry=([A-Za-z0-9_-]{{43}})", url)[1]
    assert PHONE not in url and "send your order updates to this chat" in text
    assert db.entries == [{"p_token_hash": hashlib.sha256(token.encode()).hexdigest(), "p_destination": PHONE}]
    await deliver(app, wa, "order salisbury", mid="m2")
    assert wa.sent[1]["url"] != url  # a fresh token per link


async def test_postcode_link_carries_both_hint_and_entry():
    import re

    db = FakeConfigDb()
    db.entry_result = True
    app, wa = build(db=db)
    await deliver(app, wa, "order SP1 1AA")
    assert re.search(r"/town\?via=wa&hint=[A-Za-z0-9_-]{43}&entry=[A-Za-z0-9_-]{43}", wa.sent[0]["url"])


def test_model_uses_the_same_llm_settings_as_the_restaurant_apps():
    from restaurant_agent_runtime.config.llm_setting import LLMSettings

    settings = make_settings(values(1001, llm_model="gpt-test", llm_openai_api_key="sk-test"))
    assert isinstance(settings.llm, LLMSettings)
    assert (settings.llm.model, settings.llm.openai_api_key) == ("gpt-test", "sk-test")
    assert make_settings(values(1001)).llm is None  # keys absent: follow-ups use the fixed card
    assert make_settings(values(1001, ordelo_wa_llm_model="x", ordelo_wa_llm_openai_api_key="y")).llm is None
