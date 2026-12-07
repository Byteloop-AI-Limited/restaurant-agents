"""Compose the Ordelo WA peer's bound client, LangGraph and wake routes."""

import asyncio
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Callable
from uuid import UUID

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Response
from loguru import logger
from pywa.handlers import CallbackButtonHandler, CallbackSelectionHandler, MessageHandler

from restaurant_agent_runtime.watomation.routers.thread_hooks import (
    STALE_THREAD_TERMINATION_CONCURRENCY,
    STALE_THREAD_TERMINATION_SYSTEM_MSG,
    TerminateStaleThreadsAccepted,
    TerminateStaleThreadsRequest,
)

from ordelo_wa_agent.discovery import DiscoveryClient
from ordelo_wa_agent.graph import ConversationActions
from ordelo_wa_agent.inbound import InboundHandler
from ordelo_wa_agent.links import OrderingLinks
from ordelo_wa_agent.profile_return import ProfileReturn
from ordelo_wa_agent.progress import PHONE, Progress
from ordelo_wa_agent.runner import THREAD_ID, GraphRunner
from ordelo_wa_agent.settings import APP_KEY, WABA_NAMESPACE, OrdeloWaSettings, load_settings
from ordelo_wa_agent.storefront import Storefront


@dataclass
class OrdeloWaRuntime:
    settings: OrdeloWaSettings
    wa_client: Any
    storefront: Any
    inbound: InboundHandler
    runner: GraphRunner


def _default_wa_factory(settings: OrdeloWaSettings, app: FastAPI) -> Any:
    return settings.waba.create_async_client(server=app)


def _profile_return(settings, wa_client, base):
    if not settings.profile_command_origin or not callable(base):
        return None
    try:
        return ProfileReturn(
            wa_client, inbox=settings.inbox, backend=settings.profile_command_origin, storefront=base,
            key_id=settings.profile_command_key_id, key=settings.profile_command_key,
            replay_key=settings.profile_command_replay_key,
        )
    except ValueError:
        return None


def _register_handlers(wa_client, inbound):
    wa_client.add_handlers(MessageHandler(inbound), CallbackButtonHandler(inbound.callback),
                           CallbackSelectionHandler(inbound.callback))


def _default_runner(settings, services):
    async def pool():
        if settings.pg is None:
            raise RuntimeError("The Ordelo chat graph requires a Postgres pool")
        return await settings.pg.get_pool()

    return GraphRunner.postgres(services, pool)


def _default_model(settings):
    try:
        return settings.llm.llm_client if settings.llm is not None else None
    except Exception as exc:
        logger.error("ordelo_wa: model configuration unavailable error_type={}", type(exc).__name__)
        return None


async def _process_stale(runner, candidates):
    semaphore = asyncio.Semaphore(STALE_THREAD_TERMINATION_CONCURRENCY)

    async def terminate(candidate):
        async with semaphore:
            try:
                await runner.stale_turn(candidate.thread_id, candidate.recipient, STALE_THREAD_TERMINATION_SYSTEM_MSG)
            except Exception as exc:
                logger.warning("ordelo_wa: stale thread run failed error_type={}", type(exc).__name__)

    await asyncio.gather(*(terminate(candidate) for candidate in candidates))


async def _process_wake(call, ticket, runner):
    try:
        await call(str(ticket), runner)
    except Exception as exc:
        logger.warning("ordelo_wa: wake failed error_type={}", type(exc).__name__)


def create_ordelo_wa_app(
    *,
    settings_loader: Callable[[], OrdeloWaSettings] = load_settings,
    wa_factory=_default_wa_factory,
    storefront_factory=None,
    register_handlers=_register_handlers,
    runner_factory=_default_runner,
    model_factory=_default_model,
    discovery_factory=DiscoveryClient,
) -> FastAPI:
    settings = settings_loader()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        if settings.pg is not None:
            await settings.pg.close_pool()

    app = FastAPI(title="Ordelo WhatsApp peer", lifespan=lifespan)
    wa = wa_factory(settings, app)
    storefront = storefront_factory(settings) if storefront_factory else Storefront(settings.database_client)
    progress = Progress(settings.database_client, wa, storefront)
    base = getattr(storefront, "base", None)
    actions = ConversationActions(
        wa, OrderingLinks(settings, storefront), storefront, discovery_factory(base) if callable(base) else None,
        progress, _profile_return(settings, wa, base), model_factory(settings),
    )
    runner = runner_factory(settings, actions)
    inbound = InboundHandler(settings, wa, runner)
    app.state.ordelo_wa_runtime = OrdeloWaRuntime(settings, wa, storefront, inbound, runner)
    register_handlers(wa, inbound)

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
                record = await wa.get_business_phone_number()
                number = re.sub(r"[^0-9]", "", record.display_phone_number or "")
                if not PHONE.fullmatch(number):
                    raise ValueError("Invalid phone")
                app.state.public_wa_number = number
            except Exception:
                raise HTTPException(503, "WhatsApp unavailable") from None
        return {"number": number}

    @app.post("/details-wake", include_in_schema=False, status_code=204)
    async def details_wake(ticket: UUID = Header(alias="X-Ordelo-Details")):
        await _process_wake(progress.details, ticket, runner)
        return Response(status_code=204)

    @app.post("/order-event-wake", include_in_schema=False, status_code=204)
    async def order_event_wake(background: BackgroundTasks, ticket: UUID = Header(alias="X-Ordelo-Event")):
        background.add_task(_process_wake, progress.order_event, ticket, runner)
        return Response(status_code=204)

    @app.post(
        "/thread-hooks/ORDELO_WA/terminate-stale-active-threads", include_in_schema=False,
        status_code=202, response_model=TerminateStaleThreadsAccepted,
    )
    async def stale_active_threads(body: TerminateStaleThreadsRequest, background: BackgroundTasks):
        candidates = [candidate for candidate in body.threads
                      if THREAD_ID.fullmatch(candidate.thread_id) and PHONE.fullmatch(candidate.recipient)]
        if candidates:
            background.add_task(_process_stale, runner, candidates)
        return TerminateStaleThreadsAccepted(job_run_id=body.job_run_id, received_count=len(body.threads),
                                              queued_count=len(candidates))

    return app
