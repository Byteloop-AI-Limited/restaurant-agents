"""SFCS FastAPI application assembly."""

from pywa.handlers import (
    CallbackButtonHandler,
    CallbackSelectionHandler,
    MessageHandler,
)
from pywa_async import WhatsApp
from pywa_async.types import CallbackButton, CallbackSelection, Message

from restaurant_agent_runtime.rest_agent.agent_wa_senders import (
    CallbackButtonData,
    select_service_wa_send,
)
from restaurant_agent_runtime.watomation.dedup import wa_dedup
from restaurant_agent_runtime.web import AgentBindings, create_restaurant_app
from sfcs_agent.identity import IDENTITY, PRESENTATION
from sfcs_agent.rest_agent.agent_recipe import GRAPH_ADAPTER_FACTORY


@wa_dedup
async def _reply_offline(
    wa: WhatsApp, update: Message | CallbackButton | CallbackSelection
) -> None:
    await wa.send_message(
        to=update.from_user.wa_id,
        text=(
            "We are offline and are no longer accepting orders over WhatsApp. "
            "Please call the restaurant."
        ),
    )


def create_app(*, offline_reply: bool = False, **factory_overrides):
    app = create_restaurant_app(
        identity=IDENTITY,
        presentation=PRESENTATION,
        graph_adapter_factory=GRAPH_ADAPTER_FACTORY,
        agent_bindings=AgentBindings(
            callback_data_type=CallbackButtonData,
            select_service_sender=select_service_wa_send,
        ),
        **factory_overrides,
    )
    if offline_reply:
        # Standard handlers have priority 0. PyWa stops at the first match.
        app.state.restaurant_runtime.async_wa_client.add_handlers(
            MessageHandler(_reply_offline, priority=1),
            CallbackButtonHandler(_reply_offline, priority=1),
            CallbackSelectionHandler(_reply_offline, priority=1),
        )
    return app


app = create_app(offline_reply=True)
