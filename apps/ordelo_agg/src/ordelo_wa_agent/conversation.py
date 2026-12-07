"""The peer's durable conversation: one LangGraph thread per chat, checkpointed in the shared saver tables.

SQL: OrdeloAgent ordelo_datamodels/agent_threads/ordelo_wa_threads.sql
  ConversationStore._allocate() -> ordelo_wa_thread_for_turn(p_recipient, p_touch)
  ConversationStore.followup()  -> ordelo_wa_thread_for_turn, then ordelo_wa_thread_current (recheck)
  ConversationStore.close()     -> ordelo_wa_thread_close(p_thread_id)
SQL: OrdeloAgent ordelo_datamodels/notifications/ordelo_wa_consent.sql
  ConversationStore.consent_issue() -> ordelo_wa_consent_issue; consent_sent() -> ordelo_wa_consent_sent
  ConversationStore.consent()       -> ordelo_wa_consent_choose + the close event on that thread, one transaction
Checkpoints: langgraph-checkpoint-postgres tables (checkpoints, checkpoint_blobs, checkpoint_writes), already on live.

Each storage operation borrows ONE connection from the peer's own pool, opens an explicit transaction and binds
AsyncPostgresSaver to that same connection: the thread allocation, the activity touch and the checkpoint write
commit together or not at all. No WhatsApp, REST or model I/O happens inside the transaction.

Turns for one chat are serialised by an in-process FIFO gate (one worker per peer app); the advisory lock inside
the allocator covers an overlapping process. State holds only safe, bounded events: never the raw inbound text,
phone number, postcode, pin coordinates, tokens or provider ids (the thread id is the only key in ``configurable``).
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from loguru import logger

MAX_TURNS = 12  # about six exchanges
LOCK_TIMEOUT = "3s"
STATEMENT_TIMEOUT = "5s"
ACQUIRE_TIMEOUT = 5.0


def _bounded(old: list[dict] | None, new: list[dict] | None) -> list[dict]:
    return ((old or []) + (new or []))[-MAX_TURNS:]


class ConversationState(TypedDict, total=False):
    turns: Annotated[list[dict], _bounded]


def build_state_graph():
    """Deterministic graph used only to write checkpoints: its input is the event to append, its node does nothing."""
    from langgraph.graph import END, START, StateGraph

    graph = StateGraph(ConversationState)
    graph.add_node("record", lambda state: {})
    graph.add_edge(START, "record")
    graph.add_edge("record", END)
    return graph


@dataclass(frozen=True)
class Turn:
    result: str  # created | resumed | invalid | malformed
    thread_id: str | None = None


class _Gate:
    """Per-chat FIFO lock; entries are dropped when nobody holds or waits for them."""

    def __init__(self) -> None:
        self._locks: dict[str, tuple[asyncio.Lock, int]] = {}

    def __call__(self, key: str) -> "_GateHold":
        return _GateHold(self, key)


class _GateHold:
    def __init__(self, gate: _Gate, key: str) -> None:
        self._gate, self._key = gate, key

    async def __aenter__(self) -> None:
        lock, users = self._gate._locks.get(self._key, (asyncio.Lock(), 0))
        self._gate._locks[self._key] = (lock, users + 1)
        self._lock = lock
        try:
            await lock.acquire()
        except BaseException:  # cancelled while queued: give the place back
            self._leave()
            raise

    async def __aexit__(self, *exc: Any) -> None:
        self._lock.release()
        self._leave()

    def _leave(self) -> None:
        lock, users = self._gate._locks[self._key]
        if users <= 1:
            del self._gate._locks[self._key]
        else:
            self._gate._locks[self._key] = (lock, users - 1)


class ConversationStore:
    def __init__(self, pool_provider: Callable[[], Awaitable[Any]], *, saver_factory: Callable[[Any], Any] | None = None):
        self._pool_provider = pool_provider
        self._saver_factory = saver_factory or _default_saver
        self._graph = build_state_graph()
        self._gate = _Gate()

    async def record_menu(self, sender: str) -> Turn:
        """Start or resume the chat's thread and record the deterministic menu event (no model)."""
        return await self._write(sender, {"role": "event", "kind": "menu"})

    async def _write(self, sender: str, event: dict) -> Turn:
        async with self._gate(sender):
            pool = await self._pool_provider()
            async with pool.connection(timeout=ACQUIRE_TIMEOUT) as conn:
                async with conn.transaction():
                    await conn.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
                    await conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")
                    turn = await self._allocate(conn, sender, touch=True)
                    if turn.thread_id is None:
                        return turn
                    app = self._graph.compile(checkpointer=self._saver_factory(conn))
                    await app.ainvoke({"turns": [event]}, {"configurable": {"thread_id": turn.thread_id}})
            logger.info("ordelo_wa: conversation {} event={}", turn.result, event.get("kind"))
            return turn

    async def followup(self, sender: str, question: str,
                       respond: Callable[[list[dict]], Awaitable[str | None]]) -> str | None:
        """One model turn, serialised for this chat. Returns the answer to send, or None for the fixed reply.

        1. Short transaction: resume or create the thread (the inbound counts as activity) and read its turns and
           latest root checkpoint id. Commit and release the connection.
        2. ``respond(turns)`` runs with no connection held.
        3. Short transaction: under the same lock, recheck that the thread is still the chat's active one and that
           no newer checkpoint exists; only then append the screened question and answer. A closed, replaced or
           advanced thread drops the answer (None), and nothing is written into a successor.
        """
        async with self._gate(sender):
            pool = await self._pool_provider()
            async with pool.connection(timeout=ACQUIRE_TIMEOUT) as conn:
                async with conn.transaction():
                    await self._limits(conn)
                    turn = await self._allocate(conn, sender, touch=True)
                    if turn.thread_id is None:
                        return None
                    version, turns = await self._read(conn, turn.thread_id)
            answer = await respond(turns)
            if answer is None:
                return None
            async with pool.connection(timeout=ACQUIRE_TIMEOUT) as conn:
                async with conn.transaction():
                    await self._limits(conn)
                    if await self._current(conn, sender) != turn.thread_id:
                        logger.info("ordelo_wa: conversation thread changed during the model turn; answer dropped")
                        return None
                    latest, _ = await self._read(conn, turn.thread_id)
                    if latest != version:
                        logger.info("ordelo_wa: conversation advanced during the model turn; answer dropped")
                        return None
                    app = self._graph.compile(checkpointer=self._saver_factory(conn))
                    await app.ainvoke({"turns": [{"role": "user", "text": question},
                                                 {"role": "assistant", "text": answer}]},
                                      {"configurable": {"thread_id": turn.thread_id}})
            logger.info("ordelo_wa: conversation {} event=exchange", turn.result)
            return answer

    async def _read(self, conn: Any, thread_id: str) -> tuple[str | None, list[dict]]:
        app = self._graph.compile(checkpointer=self._saver_factory(conn))
        snap = await app.aget_state({"configurable": {"thread_id": thread_id}})
        version = (getattr(snap, "config", None) or {}).get("configurable", {}).get("checkpoint_id")
        return version, list((snap.values or {}).get("turns") or [])

    @staticmethod
    async def _limits(conn: Any) -> None:
        await conn.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
        await conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")

    @staticmethod
    async def _current(conn: Any, sender: str) -> str | None:
        cur = await conn.execute("SELECT public.ordelo_wa_thread_current(%s)", (sender,))
        out = (await cur.fetchone())[0] or {}
        return out.get("thread_id") if out.get("result") == "active" else None

    async def consent(self, sender: str, token_hash: bytes, context_id: str | None) -> str:
        """A tapped Yes/No: store it, close the prompt's original thread and record the close event, atomically."""
        async with self._gate(sender):
            pool = await self._pool_provider()
            async with pool.connection(timeout=ACQUIRE_TIMEOUT) as conn:
                async with conn.transaction():
                    await self._limits(conn)
                    cur = await conn.execute("SELECT public.ordelo_wa_consent_choose(%s, %s, %s)",
                                             (sender, token_hash, context_id))
                    out = (await cur.fetchone())[0] or {}
                    result = str(out.get("result") or "invalid")
                    if result in ("yes", "no"):
                        app = self._graph.compile(checkpointer=self._saver_factory(conn))
                        await app.ainvoke({"turns": [{"role": "event", "kind": "consent", "choice": result,
                                                      "closed": True}]},
                                          {"configurable": {"thread_id": out["thread_id"]}})
            return result

    async def consent_issue(self, sender: str, thread_id: str, yes_hash: bytes, no_hash: bytes, ttl: int) -> dict:
        return await self._call("SELECT public.ordelo_wa_consent_issue(%s, %s, %s, %s, %s)",
                                (sender, thread_id, yes_hash, no_hash, ttl))

    async def consent_sent(self, sender: str, generation: int, message_id: str) -> bool:
        return bool(await self._call("SELECT public.ordelo_wa_consent_sent(%s, %s, %s)", (sender, generation, message_id)))

    async def _call(self, sql: str, params: tuple) -> Any:
        pool = await self._pool_provider()
        async with pool.connection(timeout=ACQUIRE_TIMEOUT) as conn:
            async with conn.transaction():
                await self._limits(conn)
                return (await (await conn.execute(sql, params)).fetchone())[0]

    async def close(self, thread_id: str) -> str:
        pool = await self._pool_provider()
        async with pool.connection(timeout=ACQUIRE_TIMEOUT) as conn:
            cur = await conn.execute("SELECT public.ordelo_wa_thread_close(%s)", (thread_id,))
            return (await cur.fetchone())[0]["result"]

    @staticmethod
    async def _allocate(conn: Any, sender: str, *, touch: bool) -> Turn:
        cur = await conn.execute("SELECT public.ordelo_wa_thread_for_turn(%s, %s)", (sender, touch))
        out = (await cur.fetchone())[0] or {}
        result = str(out.get("result") or "invalid")
        if result in ("created", "resumed"):
            return Turn(result, out["thread_id"])
        logger.warning("ordelo_wa: conversation thread refused result={}", result)
        return Turn(result)


def _default_saver(conn: Any) -> Any:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    return AsyncPostgresSaver(conn)
