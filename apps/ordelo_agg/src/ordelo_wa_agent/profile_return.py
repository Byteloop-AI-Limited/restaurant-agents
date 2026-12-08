"""Guest saved-address return (S1a) owned by OrdeloAgent's ordering/ordelo_wa_profile_return.sql.

The peer calls two service-role RPCs through Progress.rpc, like ordelo_wa_status and ordelo_wa_rich_claim:
  ordelo_wa_return_issue(p_sender, p_token_hash)                          -> {"result": "issued"|"limited"|"invalid"}
  ordelo_wa_return_challenge_claim(p_sender, p_challenge_hash, p_code_hash) -> {"result": "claimed"|"limited"|"invalid"}
The peer generates the continuation token and the 6-digit code; the database stores only their plain sha256 hex
digests (no HMAC key). Neither secret is logged or written to graph state. The SQL owns the limits and locks.
"""

import hashlib
import secrets
from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger

ISSUE = "ordelo_wa_return_issue"
CLAIM = "ordelo_wa_return_challenge_claim"


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class ProfileReturn:
    def __init__(self, rpc: Callable[..., Awaitable[Any]], storefront: Callable[[], Awaitable[str]] | None = None):
        self._rpc, self._storefront = rpc, storefront

    async def _result(self, name: str, **params: str) -> str | None:
        try:
            result = await self._rpc(name, **params)
        except Exception as exc:
            logger.warning("ordelo_wa: saved address rpc unavailable rpc={} error_type={}", name, type(exc).__name__)
            return None
        return result.get("result") if isinstance(result, dict) else None

    async def issue(self, sender: str) -> str | None:
        """A one-use saved-delivery continuation URL for this sender, or None (limited, invalid or unavailable)."""
        if self._storefront is None:
            return None
        token = secrets.token_urlsafe(32)
        if await self._result(ISSUE, p_sender=sender, p_token_hash=digest(token)) != "issued":
            return None
        try:
            base = (await self._storefront()).rstrip("/")
        except Exception as exc:
            logger.warning("ordelo_wa: storefront base unavailable error_type={}", type(exc).__name__)
            return None
        return f"{base}/saved-delivery#resume={token}"

    async def claim(self, sender: str, token: str) -> str | None:
        """Redeem an ORDELO-RETURN challenge (supplied out of band by the peer graph); the code to send, or None."""
        code = f"{secrets.randbelow(10**6):06}"
        result = await self._result(CLAIM, p_sender=sender, p_challenge_hash=digest(token), p_code_hash=digest(code))
        return code if result == "claimed" else None
