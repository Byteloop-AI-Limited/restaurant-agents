"""Compose the Ordelo WA peer's bound client, LangGraph, and narrow wake routes.
    . Binds one WhatsApp client and registers conversation, status and optional public-hold handlers
    . WhatsApp delivery statuses are logged by message_ref (a short digest), never by wamid or phone
  Functions/Classes
    . OrdeloWaRuntime
    . message_ref
    . log_message_status
    . create_ordelo_wa_app
    . EntryStatusRequest
    . rider_location_wake
  Routes
    . GET /thread-hooks/debug-state-by-thread: local read of an Ordelo WhatsApp checkpoint by exact ID
    . POST /entry-status: the shopping-link in-progress check OrdeloAgent calls (ADR 0030); fails with 503, never
      returns or logs the customer's phone or the token hash
    . GET /internal/activity: busy/idle counters for the external idle-suspend job; counts only, no customer data
"""

import asyncio
import hashlib
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Callable
from uuid import UUID

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request, Response
from loguru import logger
from pydantic import BaseModel, Field
from pywa import filters
from pywa.handlers import CallbackButtonHandler, CallbackSelectionHandler, MessageHandler, MessageStatusHandler

from restaurant_agent_runtime.watomation import activity
from restaurant_agent_runtime.watomation.routers.thread_hooks import (
    STALE_THREAD_TERMINATION_CONCURRENCY,
    STALE_THREAD_TERMINATION_SYSTEM_MSG,
    TerminateStaleThreadsAccepted,
    TerminateStaleThreadsRequest,
)

from ordelo_wa_agent.discovery import DiscoveryClient
from ordelo_wa_agent.graph import ConversationActions
from ordelo_wa_agent.hold import HOLD_CAMPAIGN, WhatsAppHold
from ordelo_wa_agent.hold_interactions import HoldInteractions
from ordelo_wa_agent.inbound import InboundHandler
from ordelo_wa_agent.links import OrderingLinks
from ordelo_wa_agent.progress import PHONE, Progress
from ordelo_wa_agent.runner import THREAD_ID, GraphRunner
from ordelo_wa_agent.settings import APP_KEY, WABA_NAMESPACE, OrdeloWaSettings, load_settings
from ordelo_wa_agent.storefront import Storefront


ENTRY_STATUS_BUDGET = 1.5  # under OrdeloAgent's 2 s client timeout, so OA sees our 503 rather than its own timeout
CHAT_NUMBER_BUDGET = 0.5  # a cold Graph API lookup must not use up the entry-status budget
LOCAL_DEBUG_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?", re.IGNORECASE)
PROXY_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "cf-ray", "cf-connecting-ip")


class EntryStatusRequest(BaseModel):
    token_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class DebugThreadState(BaseModel):
    thread_id: str
    is_active: bool
    state: dict[str, Any]


@dataclass
class OrdeloWaRuntime:
    settings: OrdeloWaSettings
    wa_client: Any
    storefront: Any
    inbound: InboundHandler
    runner: GraphRunner


def _default_wa_factory(settings: OrdeloWaSettings, app: FastAPI) -> Any:
    return settings.waba.create_async_client(server=app)


def message_ref(message_id: Any) -> str | None:
    """Short SHA-256 digest of a provider message id: a wamid is base64 that embeds the recipient's phone number."""
    return hashlib.sha256(str(message_id).encode()).hexdigest()[:12] if message_id else None


async def log_message_status(_client, status) -> None:
    """Log WhatsApp delivery status (sent, delivered, read, failed) by message_ref digest; never the wamid or phone."""
    error = getattr(status, "error", None)
    logger.info(
        "ordelo_wa: message status ref={} status={} error_code={}",
        message_ref(getattr(status, "id", None)), str(getattr(status, "status", None)), getattr(error, "code", None),
    )


def _register_handlers(wa_client, inbound):
    if inbound.hold is not None:
        guard = filters.new(inbound.hold.matches, name="ordelo_wa_hold")
        wa_client.add_handlers(
            MessageHandler(inbound.held_message, guard, priority=10),
            CallbackButtonHandler(inbound.held, guard, priority=10),
            CallbackSelectionHandler(inbound.held, guard, priority=10),
        )
    wa_client.add_handlers(
        MessageHandler(inbound),
        CallbackButtonHandler(inbound.callback),
        CallbackSelectionHandler(inbound.callback),
        MessageStatusHandler(log_message_status),
    )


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
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    settings = settings_loader()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        if settings.pg is not None:
            await settings.pg.close_pool()

    app = FastAPI(title="Ordelo WhatsApp peer", lifespan=lifespan)
    # Every turn, wake and stale run happens inside a request (its BackgroundTasks included), so active_requests alone
    # covers all work here; active_jobs and active_agent_runs stay 0. Work started outside a request would be invisible.
    app.add_middleware(activity.ActivityMiddleware)
    wa = wa_factory(settings, app)
    storefront = storefront_factory(settings) if storefront_factory else Storefront(settings.database_client)
    progress = Progress(settings.database_client, wa, storefront)
    base = getattr(storefront, "base", None)
    actions = ConversationActions(
        wa, OrderingLinks(settings, storefront), storefront, discovery_factory(base) if callable(base) else None,
        progress, model_factory(settings), clock=clock,
    )
    runner = runner_factory(settings, actions)
    hold = WhatsAppHold(wa, storefront, clock=lambda: clock().timestamp()) if settings.hold_enabled else None
    hold_interactions = None
    if hold is not None and HOLD_CAMPAIGN is not None:
        hold_interactions = HoldInteractions(settings.database_client, HOLD_CAMPAIGN)
    inbound = InboundHandler(settings, wa, runner, hold, hold_interactions)
    app.state.ordelo_wa_runtime = OrdeloWaRuntime(settings, wa, storefront, inbound, runner)
    register_handlers(wa, inbound)

    @app.get("/healthz", include_in_schema=False)
    async def healthz():
        return {"status": "ok"}

    @app.get("/internal/activity", include_in_schema=False)
    async def internal_activity():
        return activity.snapshot()

    @app.get("/identity")
    async def identity():
        return {"app": APP_KEY, "waba_namespace": WABA_NAMESPACE}

    @app.get(
        "/thread-hooks/debug-state-by-thread",
        tags=["thread-hooks"],
        responses={404: {"description": "Thread not found or request reached the app through a proxy"},
                   503: {"description": "Thread debugging unavailable"}},
    )
    async def debug_state_by_thread(
        thread_id: str,
        request: Request,
        response: Response,
    ) -> DebugThreadState:
        """Read an active or closed Ordelo WhatsApp thread from the local Swagger on port 3101."""
        # The local Cloudflare connector also connects over loopback. Require a
        # loopback Host and reject requests carrying any proxy headers.
        if (request.client is None or request.client.host not in {"127.0.0.1", "::1"}
                or not LOCAL_DEBUG_HOST.fullmatch(request.headers.get("host", ""))
                or any(header in request.headers for header in PROXY_HEADERS)):
            raise HTTPException(404, "Not Found")
        if not THREAD_ID.fullmatch(thread_id):
            raise HTTPException(404, "Thread not found")
        try:
            is_active = await runner.threads.owned_thread_status(thread_id)
            state = await runner.snapshot(thread_id) if is_active is not None else None
        except Exception as exc:
            logger.warning("ordelo_wa: thread debug unavailable error_type={}", type(exc).__name__)
            raise HTTPException(503, "Thread state unavailable") from None
        if is_active is None:
            raise HTTPException(404, "Thread not found")

        response.headers["Cache-Control"] = "no-store"
        return DebugThreadState(thread_id=thread_id, is_active=is_active, state=state or {})

    async def public_number() -> str:
        """The peer's own public WhatsApp number, cached on app.state after the first lookup."""
        number = getattr(app.state, "public_wa_number", None)
        if number is None:
            record = await wa.get_business_phone_number()
            number = re.sub(r"[^0-9]", "", record.display_phone_number or "")
            if not PHONE.fullmatch(number):
                raise ValueError("Invalid phone")
            app.state.public_wa_number = number
        return number

    @app.get("/web-chat")
    async def web_chat():
        try:
            return {"number": await public_number()}
        except Exception:
            raise HTTPException(503, "WhatsApp unavailable") from None

    lookup: dict[str, asyncio.Future] = {}

    async def chat_number() -> str | None:
        """The public number within CHAT_NUMBER_BUDGET, else None. A slow lookup runs on (shielded) and warms the cache."""
        task = lookup.get("task")
        if task is None or task.done():
            task = lookup["task"] = asyncio.ensure_future(public_number())
            task.add_done_callback(lambda done: done.cancelled() or done.exception())  # an unawaited failure stays quiet
        try:
            return await asyncio.wait_for(asyncio.shield(task), CHAT_NUMBER_BUDGET)
        except Exception:
            return None

    async def entry_status(token_hash: str) -> dict:
        destination = await runner.threads.entry_destination(token_hash)
        busy, order_number = await runner.in_progress_for(destination) if destination else (False, None)
        if not busy:
            return {"result": "clear"}
        return {"result": "in_progress", "order_number": order_number, "chat_number": await chat_number()}

    @app.post("/entry-status", include_in_schema=False)
    async def entry_status_route(body: EntryStatusRequest):
        """No auth header: it reveals one bit to someone who already holds the link's token (ADR 0030)."""
        try:
            result = await asyncio.wait_for(entry_status(body.token_hash), ENTRY_STATUS_BUDGET)
        except Exception as exc:
            logger.warning("ordelo_wa: entry_status result=error error_type={}", type(exc).__name__)
            raise HTTPException(503, "Entry status unavailable") from None
        logger.info("ordelo_wa: entry_status result={}", result["result"])
        return result

    @app.post("/details-wake", include_in_schema=False, status_code=204)
    async def details_wake(ticket: UUID = Header(alias="X-Ordelo-Details")):
        await _process_wake(progress.details, ticket, runner)
        return Response(status_code=204)

    @app.post("/order-event-wake", include_in_schema=False, status_code=204)
    async def order_event_wake(background: BackgroundTasks, ticket: UUID = Header(alias="X-Ordelo-Event")):
        background.add_task(_process_wake, progress.order_event, ticket, runner)
        return Response(status_code=204)

    @app.post("/rider-location-wake", include_in_schema=False, status_code=204)
    async def rider_location_wake(background: BackgroundTasks, ticket: UUID = Header(alias="X-Ordelo-Location")):
        background.add_task(_process_wake, progress.rider_location, ticket, runner)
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
