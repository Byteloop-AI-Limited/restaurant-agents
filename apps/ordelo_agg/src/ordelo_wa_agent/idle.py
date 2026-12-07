"""Idle close of Ordelo conversations, woken by the existing every-minute stale-thread job (owner decision, 7 Dec 2026).

SQL: OrdeloAgent ordelo_datamodels/agent_threads/ordelo_wa_idle.sql
  job_terminate_stale_active_threads_new() peer branch -> POST /conversation-idle-wake {job_run_id, thread_ids}
  IdleWake.run() -> ordelo_wa_idle_claim(p_thread_id) per id (REST, service_role; emergency stop = revoke it)
    'ask'    -> consent.ConsentIssuer.issue(recipient, thread_id): the Yes/No card on that exact thread
    'closed' -> nothing to send (consent suppressed, settled or in cooldown; or an unanswered card expired)
    other    -> nothing (active again, held by a paid order, retained, pending card, or not a peer thread)

The wake is unsigned: its ids are only hints. Everything that matters (thread, recipient, idleness, hold, consent)
is re-derived by ordelo_wa_idle_claim under the chat lock, so a forged or replayed wake can at most do what the
next scheduled wake would do. Ids are processed one at a time; a failure on one never stops the others.
"""

import asyncio
import re
from typing import Any

from loguru import logger

from ordelo_wa_agent.consent import ConsentIssuer

THREAD_ID = re.compile(r"^ORDELO_WA-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MAX_IDS = 200


def parse_wake(body: Any) -> list[str] | None:
    ids = body.get("thread_ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or len(ids) > MAX_IDS:
        return None
    seen: list[str] = []
    for tid in ids:
        if not isinstance(tid, str) or not THREAD_ID.fullmatch(tid):
            return None
        if tid not in seen:
            seen.append(tid)
    return seen


class IdleWake:
    def __init__(self, database_client: Any, issuer: ConsentIssuer | None) -> None:
        self._db, self._issuer = database_client, issuer
        self._lock = asyncio.Lock()  # one wake at a time; overlapping cron posts queue rather than interleave

    async def _claim(self, thread_id: str) -> dict:
        data = await asyncio.to_thread(
            lambda: self._db.rpc("ordelo_wa_idle_claim", {"p_thread_id": thread_id}).execute().data)
        return data if isinstance(data, dict) else {}

    async def run(self, thread_ids: list[str]) -> dict[str, int]:
        counts: dict[str, int] = {}
        async with self._lock:
            for tid in thread_ids:
                try:
                    out = await self._claim(tid)
                    result = str(out.get("result") or "invalid")
                    if result == "ask":
                        if self._issuer is None:
                            result = "ask_unavailable"
                        else:
                            result = "card_" + await self._issuer.issue(str(out["recipient"]), tid)
                except Exception as exc:
                    logger.warning("ordelo_wa: idle claim failed error_type={}", type(exc).__name__)
                    result = "error"
                counts[result] = counts.get(result, 0) + 1
        logger.info("ordelo_wa: idle wake {}", counts)
        return counts
