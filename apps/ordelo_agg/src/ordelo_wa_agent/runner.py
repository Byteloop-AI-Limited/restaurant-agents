"""Peer graph execution on the OrdeloAgent thread allocator and Postgres checkpointer."""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC
from typing import Any
from weakref import WeakValueDictionary

from langchain_core.messages import HumanMessage, SystemMessage
from loguru import logger
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from restaurant_agent_runtime.rest_agent.agent_runner import _repair_malformed_tool_call_tail

from ordelo_wa_agent.graph import AgentState, RunContext, build_graph, customer_input, display_name
from ordelo_wa_agent.menu_navigation import MENU_TITLES, MenuCallback

CONSENT_STALE_MSG = "Call tool `capture_marketing_consent`: this inactive chat is due for the marketing question."
THREAD_ID = re.compile(r"ORDELO_WA-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class ThreadDatabase:
    """Calls the existing OrdeloAgent thread and marketing-consent RPCs."""

    def __init__(self, pool_provider: Callable[[], Awaitable[Any]]) -> None:
        self.pool = pool_provider

    async def call(self, sql: str, params: tuple) -> Any:
        pool = await self.pool()
        async with pool.connection(timeout=5) as conn, conn.transaction():
            await conn.execute("SET LOCAL statement_timeout = '5s'")
            return (await (await conn.execute(sql, params)).fetchone())[0]

    async def allocate(self, sender: str, *, touch: bool) -> dict:
        return await self.call("SELECT public.ordelo_wa_thread_for_turn(%s, %s)", (sender, touch))

    async def current(self, sender: str) -> str | None:
        result = await self.call("SELECT public.ordelo_wa_thread_current(%s)", (sender,))
        return result.get("thread_id") if result.get("result") == "active" else None

    async def stale(self, thread_id: str, sender: str) -> str | None:
        return await self.call(
            "SELECT (SELECT CASE WHEN last_access_dtts <= CURRENT_TIMESTAMP - interval '24 hours' THEN 'idle_cap' "
            "WHEN last_access_dtts < CURRENT_TIMESTAMP - make_interval(mins => public.ordelo_wa_stale_minutes()) "
            "THEN 'idle' END FROM public.thread WHERE thread_id = %s AND recipient = %s "
            "AND agent = 'ORDELO_WA' AND is_active IS TRUE)",
            (thread_id, sender),
        )

    async def close(self, thread_id: str) -> str:
        return (await self.call("SELECT public.ordelo_wa_thread_close(%s)", (thread_id,)))["result"]

    async def consent_due(self, sender: str) -> bool:
        return (await self.call("SELECT public.ordelo_wa_consent_due(%s)", (sender,)))["result"] == "due"

    async def consent_issue(self, sender, thread_id, yes_hash, no_hash, ttl) -> dict:
        return await self.call("SELECT public.ordelo_wa_consent_issue(%s, %s, %s, %s, %s)",
                               (sender, thread_id, yes_hash, no_hash, ttl))

    async def consent_sent(self, sender, generation, message_id) -> bool:
        return await self.call("SELECT public.ordelo_wa_consent_sent(%s, %s, %s)", (sender, generation, message_id))

    async def consent(self, sender, token_hash, context_id) -> dict:
        return await self.call("SELECT public.ordelo_wa_consent_choose(%s, %s, %s)", (sender, token_hash, context_id))


class GraphRunner:
    def __init__(self, services, threads, saver_provider):
        self.services = services
        self.threads = threads
        services.threads = threads
        self._saver = saver_provider
        self._builder = build_graph(services)
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    @classmethod
    def postgres(cls, services, pool_provider):
        async def saver():
            return AsyncPostgresSaver(await pool_provider())

        return cls(services, ThreadDatabase(pool_provider), saver)

    @asynccontextmanager
    async def locked(self, sender: str):
        lock = self._locks.setdefault(sender, asyncio.Lock())
        async with lock:
            yield

    async def session(self, thread_id: str):
        if not THREAD_ID.fullmatch(thread_id):
            raise ValueError("Invalid Ordelo chat thread ID")
        return self._builder.compile(checkpointer=await self._saver()), {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": 24,
            "callbacks": [],
        }

    async def snapshot(self, thread_id: str) -> AgentState:
        graph, config = await self.session(thread_id)
        return (await graph.aget_state(config)).values

    async def customer_turn(self, sender, message_id, wa_name, *, text="", pin=None,
                            callback=None, callback_context=None, menu_callback: MenuCallback | None = None,
                            check_status: bool = False, check_order: str | None = None):
        now = self.services.clock().astimezone(UTC)
        try:
            async with self.locked(sender):
                if callback or menu_callback or check_status or (pin is not None and callback_context):
                    thread_id = await self.threads.current(sender)
                    if check_status and not thread_id:
                        thread_id = (await self.threads.allocate(sender, touch=True)).get("thread_id")
                else:
                    thread_id = (await self.threads.allocate(sender, touch=True)).get("thread_id")
                if not THREAD_ID.fullmatch(thread_id or ""):
                    return
                content, fields = customer_input(text, pin=pin)
                logger.info("ordelo_wa: turn wa_name_present={} wa_name_usable={}",
                            bool(wa_name), display_name(wa_name) is not None)
                if callback:
                    content = "[STOP confirmation choice]" if callback.action == "/OrdeloStop" else "[Marketing choice]"
                elif menu_callback:
                    content = f"[{MENU_TITLES[menu_callback.action]} selected]"
                elif check_status:
                    content = "[Check status selected]"
                await self.run(
                    RunContext(sender, thread_id, now=now, callback=callback, callback_context=callback_context,
                               menu_callback=menu_callback, check_status=check_status, check_order=check_order, **fields),
                    message=HumanMessage(content=content, id=message_id), wa_name=display_name(wa_name),
                    state_update_dict=None if callback or menu_callback or check_status else {"consent_prompt_until": 0},
                )
        except Exception as exc:
            logger.warning("ordelo_wa: customer turn failed error_type={}", type(exc).__name__)

    async def stale_turn(self, thread_id: str, sender: str, system_msg: str):
        async with self.locked(sender):
            stale = await self.threads.stale(thread_id, sender)
            if not stale:
                return
            if stale == "idle_cap":
                await self.threads.close(thread_id)
                return
            state = await self.snapshot(thread_id)
            if not state or state.get("retain_thread") is True:
                return
            if (state.get("pending_stop") or {}).get("expires", 0) > time.time():
                return  # an unanswered STOP card keeps its exact thread open for the Yes/No tap
            ask = await self.threads.consent_due(sender)
            # A pending consent card has a live callback and must keep its exact thread open.
            if state.get("consent_prompt_until", 0) > time.time():
                return
            await self.run(
                RunContext(sender, thread_id, stale=True, now=self.services.clock().astimezone(UTC)),
                message=SystemMessage(content=CONSENT_STALE_MSG if ask else system_msg),
                state_update_dict={"ask_for_consent": ask},
            )

    async def run(
        self,
        context: RunContext,
        *,
        message: HumanMessage | SystemMessage | None = None,
        wa_name: str | None = None,
        state_update_dict: AgentState | None = None,
        persist_only: bool = False,
    ):
        """Run under the sender lock, shared by webhook turns, wakes and lifecycle work."""
        graph, config = await self.session(context.thread_id)
        updates = dict(state_update_dict or {})
        state = (await graph.aget_state(config)).values
        if wa_name is not None:
            updates["wa_name"] = wa_name
        if message is not None:
            updates["messages"] = [message]
        if not persist_only and not state.get("welcomed") and not (
            context.stale or context.callback or context.menu_callback or context.check_status
        ):
            updates.setdefault("messages", []).insert(0, SystemMessage(
                content="Call tool send_welcome_message", id="ordelo-welcome-seed",
            ))
        if persist_only and context.private_kind:
            # Checkpoint the seed and private details before the send node runs.
            return await graph.ainvoke(updates, config, context=context, durability="sync")
        if updates:
            await graph.aupdate_state(config, updates, as_node="record")
        if persist_only:
            return
        await _repair_malformed_tool_call_tail(graph, config)
        durability = "sync" if context.menu_callback or context.pin is not None else "async"
        return await graph.ainvoke({"messages": []}, config, context=context, durability=durability)
