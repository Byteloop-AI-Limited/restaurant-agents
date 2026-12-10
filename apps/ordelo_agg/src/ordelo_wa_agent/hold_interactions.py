"""Record held senders via OrdeloAgent ordering/ordelo_wa_hold_interaction.sql."""

import asyncio
import hmac
from contextvars import ContextVar

from fastapi import FastAPI, Request
from loguru import logger

from ordelo_wa_agent.messages import display_name

_verified_update = ContextVar("verified_hold_update", default=False)
RECORD_TIMEOUT = 1.0


def verify_capture_source(app: FastAPI, endpoint: str, app_secret: str) -> None:
    """Authenticate the capture side effect while preserving PyWA webhook responses."""

    @app.middleware("http")
    async def mark_verified_update(request: Request, call_next):
        if request.method != "POST" or request.url.path != endpoint:
            return await call_next(request)
        signature = request.headers.get("X-Hub-Signature-256", "").encode("latin-1")
        expected = hmac.new(app_secret.encode(), await request.body(), "sha256").hexdigest()
        token = _verified_update.set(bool(app_secret) and hmac.compare_digest(signature, f"sha256={expected}".encode()))
        try:
            return await call_next(request)
        finally:
            _verified_update.reset(token)


class HoldInteractions:
    def __init__(self, database, campaign_key: str):
        self._database = database
        self._campaign_key = campaign_key

    async def record(self, sender: str, wa_name: str | None) -> None:
        if not _verified_update.get():
            logger.info("ordelo_wa: hold capture result=unverified_webhook")
            return
        try:
            await asyncio.wait_for(asyncio.to_thread(self._record, sender, wa_name), timeout=RECORD_TIMEOUT)
        except Exception as exc:
            logger.warning("ordelo_wa: hold capture result=error error_type={}", type(exc).__name__)

    def _record(self, sender: str, wa_name: str | None) -> None:
        response = self._database.rpc("ordelo_wa_hold_interaction_record", {
            "p_campaign_key": self._campaign_key, "p_sender_phone": sender, "p_wa_name": display_name(wa_name),
        }).execute()
        result = response.data.get("result")
        if result == "allowlist_unavailable":
            logger.warning("ordelo_wa: hold capture result=allowlist_unavailable")
        elif result not in {"recorded", "name_filled", "already_recorded", "overwatch"}:
            logger.warning("ordelo_wa: hold capture result=unexpected_outcome")
