"""App assembly fakes and route tests for the Ordelo WhatsApp peer.
  Functions/Classes
    . FakeConfigDb, FakeWa, build
  Key Functions:
    . FakeWa.send_location - records location pins as ordinary offline provider sends
"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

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
        if name == "ordelo_wa_hold_interaction_record":
            self.hold_records = getattr(self, "hold_records", []) + [args]
            return SimpleNamespace(execute=lambda: SimpleNamespace(data={"result": "recorded"}))
        if name == "ordelo_wa_receipt_claim":
            return SimpleNamespace(execute=lambda: SimpleNamespace(data={"result": "not_paid"}))
        if name == "ordelo_wa_entry_create":  # chat-started updates; off unless a test turns it on
            self.entries = getattr(self, "entries", []) + [args]
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=getattr(self, "entry_result", False)))
        if name == "ordelo_wa_hint_create":  # S6: a postcode hint for the storefront link
            self.hints = getattr(self, "hints", []) + [args]
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=getattr(self, "hint_result", True)))
        if name == "ordelo_wa_profile_town":
            self.profile_reads = getattr(self, "profile_reads", []) + [args]
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=getattr(self, "saved_town", None)))
        assert name in ("ordelo_wa_stop", "ordelo_wa_dual_stop", "ordelo_wa_marketing_withdraw")
        assert args == {"p_sender": PHONE}
        if name == "ordelo_wa_marketing_withdraw":  # marketing-only; a test sets marketing_result (or an exception)
            self.withdrawals = getattr(self, "withdrawals", []) + [name]
            result = getattr(self, "marketing_result", {"result": "withdrawn", "already": False})
            if isinstance(result, Exception):
                raise result
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=result))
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
        return SimpleNamespace(id=f"wamid.sent{len(self.sent)}")

    async def send_image(self, **kwargs):
        self.sent.append({**_flatten({k: v for k, v in kwargs.items() if k != "caption"}), "text": kwargs["caption"]})

    async def send_location(self, **kwargs):
        self.sent.append(_flatten(kwargs))
        return SimpleNamespace(id=f"wamid.sent{len(self.sent)}")

    async def request_location(self, **kwargs):
        result = await self.send_message(**kwargs)
        self.sent[-1]["location_request"] = True
        return result


def _flatten(kwargs):
    """A menu card is recorded as {to, text: body, url, button}; a plain text message stays {to, text}."""
    button = kwargs.pop("buttons", None)
    if isinstance(button, list):  # reply buttons (consent card) are kept as they are
        kwargs["buttons"] = button
    elif hasattr(button, "url"):
        kwargs.update(url=button.url, button=button.title)
    elif button is not None:
        kwargs["buttons"] = button
    return kwargs


def build(phone_id=1001, db=None, *, model=None, threads=None, discovery=None, clock=None, wa_factory=None, **extra):
    from langgraph.checkpoint.memory import InMemorySaver

    from ordelo_wa_agent.runner import GraphRunner

    wa = FakeWa(f"inbox-{phone_id}")
    saver = InMemorySaver()

    async def get_saver():
        return saver

    app = create_ordelo_wa_app(
        settings_loader=lambda: make_settings(values(phone_id, **extra), db),
        wa_factory=wa_factory or (lambda *_: wa), runner_factory=lambda _, actions: GraphRunner(
            actions, threads or FakeThreads(), get_saver,
        ),
        model_factory=lambda _: model, discovery_factory=lambda _: discovery,
        **({"clock": clock} if clock else {}),
    )
    return app, app.state.ordelo_wa_runtime.wa_client


class FakeThreads:
    def __init__(self):
        self.ids = {}
        self.due = False

    async def allocate(self, sender, *, touch):
        from uuid import uuid4

        if sender in self.ids:
            return {"result": "resumed", "thread_id": self.ids[sender]}
        self.ids[sender] = "ORDELO_WA-" + str(uuid4())
        return {"result": "created", "thread_id": self.ids[sender]}

    async def current(self, sender):
        return self.ids.get(sender)

    async def stale(self, thread_id, sender):
        return "idle" if self.ids.get(sender) == thread_id else None

    async def close(self, thread_id):
        self.ids = {sender: active for sender, active in self.ids.items() if thread_id != active}
        return "closed"

    async def consent_due(self, sender):
        return self.due

    async def consent_issue(self, *_):
        return {"result": "issued", "generation": 1}

    async def consent_sent(self, *_):
        return True


class FakeModel:
    def __init__(self, *replies):
        self.responses = iter(replies)
        self.inputs = []
        self.tools = {}

    def bind_tools(self, tools):
        self.tools = {tool.name: tool for tool in tools}
        return self

    async def ainvoke(self, messages):
        self.inputs.append(messages)
        reply = next(self.responses)
        if isinstance(reply, Exception):
            raise reply
        return reply


def call(tool_name, **args):
    from langchain_core.messages import AIMessage

    return AIMessage(content="", tool_calls=[{"name": tool_name, "args": args, "id": f"call_{tool_name}"}])


async def deliver(app, wa, text, *, mid="wamid.1", sender=PHONE, name="Priya", **fields):
    event = SimpleNamespace(id=mid, from_user=SimpleNamespace(wa_id=sender, name=name), text=text, **fields)
    await app.state.ordelo_wa_runtime.inbound(wa, event)


def runner(app):
    return app.state.ordelo_wa_runtime.runner


def test_two_peer_apps_keep_their_own_clients_and_inboxes():
    a_app, a_wa = build(1001)
    b_app, b_wa = build(2002)
    a_rt, b_rt = a_app.state.ordelo_wa_runtime, b_app.state.ordelo_wa_runtime
    assert a_rt.wa_client is a_wa and b_rt.wa_client is b_wa and a_wa is not b_wa
    assert a_rt.inbound._wa is a_wa and b_rt.inbound._wa is b_wa
    assert (a_rt.settings.inbox, b_rt.settings.inbox) == ("1001", "2002")
    assert len(a_wa.handlers) == 4 and len(b_wa.handlers) == 4
    with TestClient(a_app) as client:
        assert client.get("/identity").json() == {"app": "ORDELO_WA", "waba_namespace": "ordelo_wa"}
        assert client.get("/healthz").json() == {"status": "ok"}
        # The backend reaches the peer only through its named routes (e.g. /entry-status). The only /internal one is the read-only activity report.
        assert client.post("/internal/challenge-delivery", content=b"{}").status_code == 404


@pytest.mark.parametrize("status,code", [("sent", None), ("delivered", None), ("read", None), ("failed", 131026)])
async def test_message_status_is_logged_by_message_id_without_the_phone(status, code):
    from loguru import logger
    from pywa.handlers import MessageStatusHandler
    from pywa.types.message_status import MessageStatusType

    from ordelo_wa_agent.app import log_message_status, message_ref

    _app, wa = build(1001)
    handler, = [h for h in wa.handlers if isinstance(h, MessageStatusHandler)]
    assert handler._callback is log_message_status
    lines = []
    sink = logger.add(lambda message: lines.append(str(message)), level="INFO")
    try:
        await log_message_status(wa, SimpleNamespace(
            id="wamid.status1", status=MessageStatusType(status), from_user=SimpleNamespace(wa_id=PHONE, name="Priya"),
            error=SimpleNamespace(code=code, message=f"phone {PHONE}") if code else None,
        ))
    finally:
        logger.remove(sink)
    line, = lines
    assert f"ref={message_ref('wamid.status1')} status={status} error_code={code}" in line and "wamid" not in line
    assert PHONE not in line and "Priya" not in line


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
        assert not module.startswith("restaurant_agent_runtime.web"), module
    assert not names & {"create_restaurant_app", "RestaurantIdentity", "RestaurantRuntime", "OperationalLookupCache",
                        "GraphAdapter", "ThreadHandler"}
    # The only outbound HTTP outside WhatsApp is the narrowly scoped S6 and S1 clients (S1a uses service-role RPCs).
    users = {p.name for p in (Path(__file__).parents[1] / "src/ordelo_wa_agent").rglob("*.py") if "httpx" in p.read_text()}
    assert users <= {"location.py", "discovery.py"}, users


def test_default_database_client_uses_the_service_key(monkeypatch):
    from restaurant_agent_runtime.config import pg_setting

    calls = []
    monkeypatch.setattr(pg_setting, "create_client", lambda url, key: calls.append((url, key)) or "client")
    db = {"sbase_ordelo_db_uri": "postgresql://u:p@localhost/db", "sbase_ordelo_vec_db_uri": "postgresql://u:p@localhost/v",
          "sbase_ordelo_rest_url": "https://example.supabase.co", "sbase_ordelo_rest_key": "anon",
          "sbase_ordelo_service_key": "service-key"}
    settings = settings_from_values(values(1001, **db))
    assert settings.database_client == "client" and calls == [("https://example.supabase.co", "service-key")]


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


def _meta_update(text: str, message_id: str) -> bytes:
    import json

    value = {
        "metadata": {"display_phone_number": "441111111111", "phone_number_id": "1001"},
        "contacts": [{"wa_id": PHONE, "profile": {"name": "Test Customer"}}],
        "messages": [{"from": PHONE, "id": message_id, "timestamp": "1700000000", "type": "text", "text": {"body": text}}],
    }
    return json.dumps({"entry": [{"id": "test-account", "changes": [{"field": "messages", "value": value}]}]}).encode()


def test_model_uses_the_same_llm_settings_as_the_restaurant_apps():
    from restaurant_agent_runtime.config.llm_setting import LLMSettings

    settings = make_settings(values(1001, llm_model="gpt-test", llm_openai_api_key="sk-test"))
    assert isinstance(settings.llm, LLMSettings)
    assert (settings.llm.model, settings.llm.openai_api_key) == ("gpt-test", "sk-test")
    assert make_settings(values(1001)).llm is None  # keys absent: the graph runs without a model
    assert make_settings(values(1001, ordelo_wa_llm_model="x", ordelo_wa_llm_openai_api_key="y")).llm is None
