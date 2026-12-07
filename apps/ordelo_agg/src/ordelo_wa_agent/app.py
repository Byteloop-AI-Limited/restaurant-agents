"""Ordelo WhatsApp peer composition (ADR-0026). Not a restaurant: no RestaurantIdentity or factory.

create_ordelo_wa_app builds one runtime: settings for the ``ordelo_wa`` namespace, ONE server-bound
WhatsApp client, the storefront link source, the conversation store (durable thread per chat) and the inbound
handler. The pool behind the conversation store is closed by the app lifespan. Routes: /healthz, /identity
(sanitised), /web-chat, the delivery wakeup and the PyWa webhook.
"""

import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID
from typing import Any, Callable

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request, Response

from ordelo_wa_agent.agent import Responder
from ordelo_wa_agent.consent import ConsentCallback, ConsentIssuer, is_consent_callback
from ordelo_wa_agent.idle import IdleWake, parse_wake
from ordelo_wa_agent.conversation import ConversationStore
from ordelo_wa_agent.inbound import InboundHandler
from ordelo_wa_agent.progress import PHONE, Progress
from ordelo_wa_agent.settings import APP_KEY, WABA_NAMESPACE, OrdeloWaSettings, load_settings
from ordelo_wa_agent.storefront import Storefront


@dataclass
class OrdeloWaRuntime:
    settings: OrdeloWaSettings
    wa_client: Any
    storefront: Any
    inbound: InboundHandler
    conversation: Any = None


def _default_wa_factory(settings: OrdeloWaSettings, app: FastAPI) -> Any:
    return settings.waba.create_async_client(server=app)


def _default_storefront(settings: OrdeloWaSettings) -> Any:
    return Storefront(settings.database_client)


def _default_conversation(settings: OrdeloWaSettings) -> Any:
    """None without a pool (tests): the fixed replies still work, nothing is recorded."""
    if settings.pg is None:
        return None
    return ConversationStore(settings.pg.get_pool)


def _default_responder(settings: OrdeloWaSettings) -> Any:
    """None without the shared llm_* settings: follow-ups then get the fixed card."""
    if settings.llm is None:
        return None
    try:
        return Responder(settings.llm.llm_client)
    except Exception as exc:  # misconfiguration must not stop the fixed replies
        from loguru import logger

        logger.error("ordelo_wa: model unavailable error_type={}", type(exc).__name__)
        return None


def _register_handlers(wa_client: Any, inbound: InboundHandler, consent: Any = None) -> None:
    from pywa import filters
    from pywa.handlers import CallbackButtonHandler, MessageHandler

    handlers = [MessageHandler(inbound)]
    if consent is not None:  # only this peer's strict consent action; never a restaurant /SelectConsent
        handlers.append(CallbackButtonHandler(callback=consent, filters=filters.new(is_consent_callback)))
    wa_client.add_handlers(*handlers)


def create_ordelo_wa_app(
    *,
    settings_loader: Callable[[], OrdeloWaSettings] = load_settings,
    wa_factory: Callable[[OrdeloWaSettings, FastAPI], Any] = _default_wa_factory,
    storefront_factory: Callable[[OrdeloWaSettings], Any] = _default_storefront,
    register_handlers: Callable[..., None] = _register_handlers,
    conversation_factory: Callable[[OrdeloWaSettings], Any] = _default_conversation,
    responder_factory: Callable[[OrdeloWaSettings], Any] = _default_responder,
) -> FastAPI:
    settings = settings_loader()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        if settings.pg is not None:
            await settings.pg.close_pool()

    app = FastAPI(title="Ordelo WhatsApp peer", lifespan=lifespan)
    wa_client = wa_factory(settings, app)
    storefront = storefront_factory(settings)
    progress = Progress(settings.database_client, wa_client, storefront)
    conversation = conversation_factory(settings)
    inbound = InboundHandler(settings, wa_client, storefront, progress, conversation=conversation,
                             responder=responder_factory(settings))
    app.state.ordelo_wa_runtime = OrdeloWaRuntime(settings, wa_client, storefront, inbound, conversation)
    consent = ConsentCallback(settings, wa_client, conversation) if conversation is not None else None
    register_handlers(wa_client, inbound, consent)
    idle = IdleWake(settings.database_client,
                    ConsentIssuer(wa_client, conversation) if conversation is not None else None)
    app.state.ordelo_wa_idle = idle

    @app.get("/healthz", include_in_schema=False)
    async def healthz():
        return {"status": "ok"}

    @app.get("/identity")
    async def identity():
        return {"app": APP_KEY, "waba_namespace": WABA_NAMESPACE}

    @app.get("/web-chat")
    async def web_chat():
        number = getattr(app.state, "public_wa_number", None)
        if number is None:
            try:
                record = await wa_client.get_business_phone_number()
                number = re.sub(r"[^0-9]", "", record.display_phone_number or "")
                if not PHONE.fullmatch(number):
                    raise ValueError("Invalid phone")
                app.state.public_wa_number = number
            except Exception:
                raise HTTPException(503, "WhatsApp unavailable") from None
        return {"number": number}

    @app.post("/details-wake", include_in_schema=False, status_code=204)
    async def details_wake(ticket: UUID = Header(alias="X-Ordelo-Details")):
        await progress.details(str(ticket))
        return Response(status_code=204)

    @app.post("/conversation-idle-wake", include_in_schema=False, status_code=202)
    async def conversation_idle_wake(request: Request, background: BackgroundTasks):
        """From the stale-thread job's peer branch. Ids are hints; ordelo_wa_idle_claim re-derives everything."""
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "Invalid body") from None
        ids = parse_wake(body)
        if ids is None:
            raise HTTPException(400, "Invalid thread ids")
        if ids:
            background.add_task(idle.run, ids)
        return {"accepted": len(ids)}

    @app.post("/progress-wake", include_in_schema=False, status_code=204)
    async def progress_wake(ticket: UUID = Header(alias="X-Ordelo-Delivery")):
        await progress.deliver(str(ticket))
        return Response(status_code=204)

    return app
