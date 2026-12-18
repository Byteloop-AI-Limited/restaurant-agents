"""Offline privacy routing: policy copy is app-selected, never model- or customer-selected."""

import pytest

from ordelo_wa_agent import privacy
from ordelo_wa_agent.graph import customer_input

from test_app import FakeModel, build, call, deliver, runner
from test_conversation import ORDER, ClaimDb, event, state, wake

ORIGIN = "https://restaurant.ordelo.app"


@pytest.mark.parametrize(("question", "path", "fact"), [
    ("What cookies do you use?", "/cookies", "basket"),
    ("Is this AI?", "/privacy#ai-and-whatsapp", "large language model"),
    ("Am I talking to a bot?", "/privacy#ai-and-whatsapp", "large language model"),
    ("Do you use cookies to track me?", "/cookies", "basket"),
    ("Do you train on my chats?", "/privacy#ai-and-whatsapp", "privacy@byteloop.ai"),
    ("How do I forget my address?", "/privacy#saved-delivery-details", "past order records"),
    ("How do I forget my saved address?", "/privacy#saved-delivery-details", "past order records"),
    ("Why am I getting offers on WhatsApp?", "/privacy#offers-and-marketing", "separate choice"),
    ("Why am I getting offers?", "/privacy#offers-and-marketing", "separate choice"),
    ("How do I get a copy of my data?", "/privacy", "privacy@byteloop.ai"),
])
async def test_first_and_followup_policy_answers(question, path, fact):
    db = ClaimDb()
    db.rows["RESTAURANT_MENU_APP_URL"] = ORIGIN
    model = FakeModel()
    app, wa = build(db=db, model=model)
    await deliver(app, wa, question)
    first = wa.sent[-1]["text"]
    assert "AI assistant" in first and ORIGIN + path in first and fact in first
    assert first.count(ORIGIN + path) == 1
    assert (await state(app))["welcomed"]
    assert not model.inputs
    await deliver(app, wa, question + " https://evil.test/privacy?token=secret", mid="w2")
    followup = wa.sent[-1]["text"]
    assert ORIGIN + path in followup and "evil.test" not in followup and "token=" not in followup
    assert followup.count(ORIGIN + path) == 1
    assert not db.requests


@pytest.mark.parametrize("text", [
    "Do you sell chocolate chip cookies?", "Any offers on pizza?",
    "What offers are available for delivery?", "Please change my delivery address to 10 Test Road",
    "Can I change the delivery address on my order?",
    "Do you have cookies?", "any cookies for dessert?", "Can I get cookies and ice cream?",
    "I'm on the train, can I collect?", "Is there a bot discount?",
    "My address is 10 High St, please remember it", "Please deliver to my saved address",
    "Any offers today?", "What offers do you have on pizza?",
])
def test_ordinary_commerce_and_order_changes_not_policy(text):
    assert not privacy.topics(text)


def test_policy_phrasings_match():
    assert "ai" in privacy.topics("Do you train on my chats?")
    assert "offers" in privacy.topics("How do I stop receiving messages?")
    assert "privacy" in privacy.topics("How do I get a copy of my data?")


@pytest.mark.parametrize("text", [
    "How do cookies let me track my order?", "Why do you store my order status?",
])
def test_general_policy_questions_do_not_become_status_requests(text):
    assert privacy.topics(text)
    assert not privacy.asks_status(text)


async def test_ordinary_offers_question_still_uses_discovery():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    discovery = SimpleNamespace(read=AsyncMock(return_value={"items": [{"name": "Pizza"}]}))
    model = FakeModel(call("search_menu", query="pizza"),
                      call("send_welcome_message", answer="Here is a pizza."))
    app, wa = build(model=model, discovery=discovery)
    await deliver(app, wa, "Any offers on pizza?")
    assert discovery.read.await_count == 1
    welcome, location = wa.sent
    assert "Here is a pizza" in welcome["text"]
    assert all("privacy#" not in card["text"] for card in (welcome, location))


async def test_active_order_policy_does_not_fetch_or_expose_order():
    db = ClaimDb()
    db.rows["RESTAURANT_MENU_APP_URL"] = ORIGIN
    model = FakeModel(call("send_welcome_message"))
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "Hi")
    wake(app, event(db, await runner(app).threads.current("447700900123"), 1))
    db.requests.clear()
    await deliver(app, wa, "Why do you store my order status?", mid="w2")
    assert not db.requests
    sent = wa.sent[-1]
    assert ORDER not in sent["text"] and ORIGIN + "/privacy" in sent["text"]
    assert "evil" not in sent["text"] and "token" not in sent["text"].casefold()
    titles = [getattr(b, "title", None) for b in sent.get("buttons") or []]
    assert "Check status" in titles or "Track order" in titles
    assert not any(getattr(b, "url", None) for b in sent.get("buttons") or [])
    assert "reply_to_message_id" not in sent or not sent["reply_to_message_id"]
    assert len(model.inputs) == 1


async def test_mixed_status_uses_scoped_status_and_app_policy_once():
    db = ClaimDb()
    db.rows["RESTAURANT_MENU_APP_URL"] = ORIGIN
    db.status = [{"order_number": ORDER, "state": "preparing", "collection": False}]
    model = FakeModel(call("send_welcome_message"),
                      call("send_options", text="Your order is preparing. https://evil.test/?token=bad"))
    app, wa = build(db=db, model=model)
    await deliver(app, wa, "Hi")
    wake(app, event(db, await runner(app).threads.current("447700900123"), 1))
    db.requests.clear()
    await deliver(app, wa, "What cookies do you use and where is my order?", mid="w2")
    assert [name for name, _ in db.requests].count("ordelo_wa_status") == 1
    text = wa.sent[-1]["text"]
    assert "preparing" in text and text.count(ORIGIN + "/cookies") == 1
    assert "evil.test" not in text and "token=bad" not in text


@pytest.mark.parametrize(("text", "scope"), [
    ("STOP", "clarify"), ("Can you stop sending me order updates?", "clarify"),
    ("Please stop sending marketing messages", "marketing"),
])
async def test_explicit_stop_is_handled_without_a_card(text, scope):
    """ADR-0035: an explicit opt-out is never treated as a privacy question and never gets a Yes/No card."""
    db = ClaimDb()
    db.marketing_result = {"result": "withdrawn", "already": False}
    app, wa = build(db=db, model=FakeModel(RuntimeError("offline")))
    assert customer_input(text)[1]["stop_scope"] == scope
    await deliver(app, wa, text)
    assert not any(sent.get("buttons") for sent in wa.sent)
    assert not getattr(db, "stops", [])
    assert getattr(db, "withdrawals", []) == (["ordelo_wa_marketing_withdraw"] if scope == "marketing" else [])


async def test_opt_out_question_is_information_not_stop():
    db = ClaimDb()
    db.rows["RESTAURANT_MENU_APP_URL"] = ORIGIN
    app, wa = build(db=db, model=FakeModel())
    await deliver(app, wa, "How do I stop receiving messages?")
    assert ORIGIN + "/privacy#offers-and-marketing" in wa.sent[-1]["text"]
    assert not getattr(db, "stops", []) and not (await state(app)).get("pending_stop")


async def test_untrusted_or_non_origin_config_never_becomes_a_policy_link():
    db = ClaimDb()
    db.rows["RESTAURANT_MENU_APP_URL"] = "https://evil.test/path?token=bad"
    app, wa = build(db=db, model=FakeModel())
    await deliver(app, wa, "What cookies do you use?")
    assert "evil.test" not in wa.sent[-1]["text"] and "privacy@byteloop.ai" in wa.sent[-1]["text"]


def test_prompt_lists_public_policy_links():
    from ordelo_wa_agent.graph import PROMPT
    for path in ("/cookies", "/privacy", "/privacy#saved-delivery-details", "/privacy#offers-and-marketing",
                 "/privacy#ai-and-whatsapp"):
        assert f"https://restaurant.ordelo.app{path}\n" in PROMPT
