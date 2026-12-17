"""Peer graph execution on the OrdeloAgent thread allocator and Postgres checkpointer.
  Functions/Classes
    . ThreadDatabase, GraphRunner
  Key Functions:
    . GraphRunner.customer_turn - supplies the inbound WhatsApp message id to customer-scoped tools
    . ThreadDatabase.owned_thread_status - reads the stored owner and active flag for operator inspection
"""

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

from ordelo_wa_agent.graph import (
    WELCOME_SEED, AgentState, RunContext, build_graph, customer_input, in_progress, open_order, reconcile_status,
    tracked_order,
)
from ordelo_wa_agent.menu_navigation import MENU_TITLES, MenuCallback
from ordelo_wa_agent.messages import display_name
from ordelo_wa_agent.send import ThreadedSender, quote_for
from ordelo_wa_agent.operator_commands import DEBUG, RESET, RESET_DONE, RESET_REFUSED, debug_text

CONSENT_STALE_MSG = "Call tool `capture_marketing_consent`: this inactive chat is due for the marketing question."
TURN_FAILED = "Sorry, something went wrong on our side. Please try again in a moment."
THREAD_ID = re.compile(r"ORDELO_WA-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class ThreadDatabase:
    """Calls the OrdeloAgent thread and consent RPCs and reads thread ownership."""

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

    async def owned_thread_status(self, thread_id: str) -> bool | None:
        """True for active, False for closed, and None for a missing or foreign thread."""
        return await self.call(
            "SELECT (SELECT is_active FROM public.thread WHERE thread_id = %s AND agent = 'ORDELO_WA')",
            (thread_id,),
        )

    async def entry_destination(self, token_hash: str) -> str | None:
        """The phone number of a shopping link's entry (expired or not), or None; see ordering/ordelo_wa_entry.sql."""
        return await self.call("SELECT public.ordelo_wa_entry_destination(%s)", (token_hash,))

    async def stale(self, thread_id: str, sender: str) -> str | None:
        """'idle_cap', 'idle' or None. The idle test is the stale job's own predicate (idle timeout plus checkout grace,
        OrdeloAgent agent_threads/ordelo_wa_threads.sql ordelo_wa_thread_close_due), so job and recheck agree."""
        return await self.call(
            "SELECT (SELECT CASE WHEN last_access_dtts <= CURRENT_TIMESTAMP - interval '24 hours' THEN 'idle_cap' "
            "WHEN public.ordelo_wa_thread_close_due(thread_id, recipient) "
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

    async def in_progress_for(self, sender: str) -> tuple[bool, str | None]:
        """Recheck one blocking linked order under the chat lock, then preserve any other open orders."""
        async with self.locked(sender):
            thread_id = await self.threads.current(sender)
            state = await self.snapshot(thread_id) if thread_id else None
            if not state or not in_progress(state):
                return False, None
            order = open_order(state)
            if not order:
                return True, None  # legacy retained checkpoint without a linked order
            number = order["order_number"]
            result = await self.services.progress.status(sender, number, now=self.services.clock().astimezone(UTC))
            updates = reconcile_status(state, number, result)
            if updates:
                await self.run(RunContext(sender, thread_id), persist_only=True, state_update_dict=updates)
                state = {**state, **updates}
            if not in_progress(state):
                return False, None
            order = open_order(state)
            return True, order["order_number"] if order else None

    async def customer_turn(self, sender, message_id, wa_name, *, text="", pin=None,
                            callback=None, callback_context=None, menu_callback: MenuCallback | None = None,
                            check_status: bool = False, check_order: str | None = None):
        now = self.services.clock().astimezone(UTC)
        context = None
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
                    content = f"[Check status selected: {check_order}]" if check_order else "[Check status selected]"
                context = RunContext(
                    sender, thread_id, now=now, callback=callback, callback_context=callback_context,
                    menu_callback=menu_callback, check_status=check_status, check_order=check_order,
                    message_id=message_id, **fields)
                await self.run(
                    context,
                    message=HumanMessage(content=content, id=message_id), wa_name=display_name(wa_name),
                    state_update_dict=None if callback or menu_callback or check_status else {"consent_prompt_until": 0},
                )
                if check_status and not context.wa_client.attempted:
                    # Model failures and empty model responses must not strand a fresh thread silently.
                    state = await self.snapshot(thread_id)
                    result, updates = await self.services.status(context, state, check_order, all_orders=True)
                    orders = result.get("orders") or []
                    if len(orders) > 1:
                        await self.services.status_choices(context, "Which order do you mean?", orders)
                    elif orders:
                        await self.services.text_reply(context, {**state, **updates}, orders[0]["progress"])
                    else:
                        updates.update(await self.services.menu(context, state))
                    await self.run(RunContext(sender, thread_id), persist_only=True, state_update_dict=updates)
        except Exception as exc:
            logger.warning("ordelo_wa: customer turn failed error_type={}", type(exc).__name__)
            # Send one honest fallback unless this turn already tried to send (an ambiguous attempt may have
            # reached the customer). A failed fallback is logged and never raised.
            # A STOP / opt-out turn stays silent on failure (the customer asked us to stop messaging).
            if not getattr(getattr(context, "wa_client", None), "attempted", False) and not getattr(
                    context, "stop_scope", False):
                try:
                    await self.services.wa.send_message(to=sender, text=TURN_FAILED)
                except Exception as fallback_exc:
                    logger.warning("ordelo_wa: fallback reply failed error_type={}", type(fallback_exc).__name__)

    async def operator_command(self, sender: str, name: str):
        """/reset or /debug: answered outside the graph, never recorded, never allocates a thread."""
        try:
            async with self.locked(sender):
                is_overwatch = getattr(self.services.storefront, "is_overwatch", None)
                allowed = bool(is_overwatch) and await is_overwatch(sender)
                logger.info("ordelo_wa: operator command={} allowed={}", name, allowed)
                if not allowed:
                    if name == RESET:
                        await self.services.wa.send_message(to=sender, text=RESET_REFUSED)
                    return
                thread_id = await self.threads.current(sender)
                if name == RESET:
                    if thread_id:
                        await self.threads.close(thread_id)
                    await self.services.wa.send_message(to=sender, text=RESET_DONE)
                elif name == DEBUG:
                    state = await self.snapshot(thread_id) if thread_id else None
                    await self.services.wa.send_message(to=sender, text=debug_text(thread_id, state))
        except Exception as exc:
            logger.warning("ordelo_wa: operator command failed error_type={}", type(exc).__name__)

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
        if context.wa_client is None:
            merged = {**state, **updates}
            # B5: ordinary replies quote only the receipt of the one order this chat is tracking.
            order = tracked_order(merged) if merged.get("linked_orders") else merged.get("order_number")
            context.wa_client = ThreadedSender(self.services.wa, merged, event=bool(context.event),
                                               order_number=(context.event or {}).get("order_number"),
                                               default_quote=quote_for(merged, order))
        if wa_name is not None:
            updates["wa_name"] = wa_name
        if message is not None:
            updates["messages"] = [message]
        if not persist_only and not state.get("welcomed") and not (
            context.stale or context.event or context.callback or context.menu_callback or context.check_status or context.token_kind
        ):  # a token turn ends in redeem, which sends its own fixed outcome and marks the chat welcomed
            updates.setdefault("messages", []).insert(0, SystemMessage(
                content="Call tool send_welcome_message", id=WELCOME_SEED,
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
