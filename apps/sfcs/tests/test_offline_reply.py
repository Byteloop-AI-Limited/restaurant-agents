import json
import runpy
from functools import partial
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock
from uuid import uuid4

import pytest
from pywa_async import WhatsApp

from restaurant_agent_runtime import RestaurantSettingsBundle
from restaurant_agent_runtime.web import create_restaurant_app


CUSTOMER = "447700900123"
PHONE_ID = "111"
ADDRESS_BUTTON = {
    "type": "interactive",
    "interactive": {
        "type": "button_reply",
        "button_reply": {
            "id": json.dumps(
                {
                    "action": "/ConfirmDeliveryAddress",
                    "recipient": CUSTOMER,
                    "response": "Yes",
                    "human_msg": "I want delivery",
                }
            ),
            "title": "Yes",
        },
    },
}


@pytest.fixture
def sfcs(monkeypatch):
    graph_run = AsyncMock()
    send_message = AsyncMock()
    monkeypatch.setattr(WhatsApp, "send_message", send_message)
    monkeypatch.setattr(
        "sfcs_agent.rest_agent.agent_recipe.GRAPH_ADAPTER_FACTORY",
        lambda runtime: SimpleNamespace(run_rest_graph_with_custom_msg=graph_run),
    )
    monkeypatch.setattr(
        "restaurant_agent_runtime.web.create_restaurant_app",
        partial(
            create_restaurant_app,
            settings_loader=lambda identity: RestaurantSettingsBundle(
                project=None,
                database=None,
                database_client=None,
                llm=None,
                payment=None,
                maps=None,
                waba=None,
            ),
            async_wa_factory=lambda waba, app: WhatsApp(
                token="test-token",
                phone_id=PHONE_ID,
                server=app,
                verify_token="test-verify-token",
                validate_updates=False,
                continue_handling=False,
            ),
            sync_wa_factory=lambda waba: None,
        ),
    )
    return runpy.run_module("sfcs_agent.main"), graph_run, send_message


async def _deliver(app, message):
    wa = app.state.restaurant_runtime.async_wa_client
    value = {
        "metadata": {
            "display_phone_number": "441111111111",
            "phone_number_id": PHONE_ID,
        },
        "contacts": [{"wa_id": CUSTOMER, "profile": {"name": "Test Customer"}}],
        "messages": [
            {
                "from": CUSTOMER,
                "id": str(uuid4()),
                "timestamp": "1700000000",
                "context": {"from": PHONE_ID, "id": "original-message"},
                **message,
            }
        ],
    }
    update = {
        "entry": [
            {"id": "test-account", "changes": [{"field": "messages", "value": value}]}
        ]
    }
    _, status = await wa.webhook_update_handler(update=json.dumps(update).encode())
    assert status == 200


@pytest.mark.parametrize(
    "message",
    [
        {"type": "text", "text": {"body": "I want to order"}},
        ADDRESS_BUTTON,
        {
            "type": "interactive",
            "interactive": {
                "type": "list_reply",
                "list_reply": {
                    "id": '{"action":"/SelectEnquiry","human_msg":"I want to share feedback"}',
                    "title": "Share feedback",
                },
            },
        },
    ],
    ids=["message", "button", "list-selection"],
)
async def test_offline_reply_takes_priority_over_standard_handlers(sfcs, message):
    module, graph_run, send_message = sfcs

    await _deliver(module["create_app"](offline_reply=True), message)

    send_message.assert_awaited_once_with(
        to=CUSTOMER,
        text=(
            "We are offline and are no longer accepting orders over WhatsApp. "
            "Please call the restaurant."
        ),
    )
    graph_run.assert_not_awaited()


async def test_default_sfcs_app_handles_callback(sfcs):
    module, graph_run, send_message = sfcs

    await _deliver(module["app"], ADDRESS_BUTTON)

    graph_run.assert_awaited_once()
    send_message.assert_not_awaited()


async def test_default_sfcs_app_routes_text_to_graph(sfcs, monkeypatch):
    module, graph_run, send_message = sfcs
    app = module["app"]
    lookups = app.state.restaurant_runtime.operational_lookups
    monkeypatch.setattr(lookups, "is_open", lambda recipient, at: True)
    monkeypatch.setattr(WhatsApp, "indicate_typing", AsyncMock())

    await _deliver(app, {"type": "text", "text": {"body": "Hello"}})

    graph_run.assert_awaited_once_with(
        human_msg="Hello", recipient=CUSTOMER, wa_name="Test Customer", wa_msg_id=ANY
    )
    send_message.assert_not_awaited()
