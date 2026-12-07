"""Ordelo WhatsApp peer composition (ADR-0026). Not a restaurant: no RestaurantIdentity or factory.

create_ordelo_wa_app builds one runtime: settings for the ``ordelo_wa`` namespace, ONE server-bound
WhatsApp client, the storefront link source and the inbound handler. Routes: /healthz, /identity
(sanitised) and the PyWa webhook. No internal routes and no backend calls (owner decision, 6 December 2026).
"""

from dataclasses import dataclass
from typing import Any, Callable

from fastapi import FastAPI

from ordelo_wa_agent.inbound import InboundHandler
from ordelo_wa_agent.settings import APP_KEY, WABA_NAMESPACE, OrdeloWaSettings, load_settings
from ordelo_wa_agent.storefront import Storefront


@dataclass
class OrdeloWaRuntime:
    settings: OrdeloWaSettings
    wa_client: Any
    storefront: Any
    inbound: InboundHandler


def _default_wa_factory(settings: OrdeloWaSettings, app: FastAPI) -> Any:
    return settings.waba.create_async_client(server=app)


def _default_storefront(settings: OrdeloWaSettings) -> Any:
    return Storefront(settings.database_client)


def _register_handlers(wa_client: Any, inbound: InboundHandler) -> None:
    from pywa.handlers import MessageHandler

    wa_client.add_handlers(MessageHandler(inbound))


def create_ordelo_wa_app(
    *,
    settings_loader: Callable[[], OrdeloWaSettings] = load_settings,
    wa_factory: Callable[[OrdeloWaSettings, FastAPI], Any] = _default_wa_factory,
    storefront_factory: Callable[[OrdeloWaSettings], Any] = _default_storefront,
    register_handlers: Callable[[Any, InboundHandler], None] = _register_handlers,
) -> FastAPI:
    settings = settings_loader()
    app = FastAPI(title="Ordelo WhatsApp peer")
    wa_client = wa_factory(settings, app)
    storefront = storefront_factory(settings)
    inbound = InboundHandler(settings, wa_client, storefront)
    app.state.ordelo_wa_runtime = OrdeloWaRuntime(settings, wa_client, storefront, inbound)
    register_handlers(wa_client, inbound)

    @app.get("/healthz", include_in_schema=False)
    async def healthz():
        return {"status": "ok"}

    @app.get("/identity")
    async def identity():
        return {"app": APP_KEY, "waba_namespace": WABA_NAMESPACE}

    return app
