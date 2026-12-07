"""Redeem an ORDELO-RETURN challenge (token supplied out of band by the peer graph) for a saved-address code."""

import asyncio
import hashlib
import hmac
import json
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

import httpx
from loguru import logger



def _origin(raw: str) -> str:
    value = raw.rstrip("/")
    parts = urlsplit(value)
    if (
        parts.scheme != "https" or not parts.hostname or parts.username is not None
        or parts.password is not None or parts.path or parts.query or parts.fragment
    ):
        raise ValueError("Expected an approved HTTPS origin")
    return value


class ProfileReturn:
    def __init__(self, wa, *, inbox: str, backend: str, storefront: Callable[[], Awaitable[str]],
                 key_id: str, key: str, replay_key: str):
        if not key_id or len(key) < 32 or len(replay_key) < 32:
            raise ValueError("Incomplete profile command signing configuration")
        self._wa, self._inbox = wa, inbox
        self._endpoint = _origin(backend) + "/internal/peer-commands"
        self._storefront = storefront
        self._key_id, self._key, self._replay_key = key_id, key.encode(), replay_key.encode()

    async def _command(self, operation: str, sender: str, field: str, digest: str) -> dict:
        payload = {"sender": sender, field: digest}
        body = json.dumps(payload, separators=(",", ":")).encode()
        stable = "\0".join((operation, self._inbox, sender, digest)).encode()
        issued = int(time.time())
        assertion = {
            "version": 1, "key_id": self._key_id, "caller": "ORDELO_WA", "operation": operation,
            "inbox": self._inbox, "audience": "ordelo-agent/peer-commands", "issued_at": issued,
            "expires_at": issued + 30, "nonce": secrets.token_urlsafe(32),
            "idempotency_key": hmac.new(self._replay_key, stable, hashlib.sha256).hexdigest(),
            "body_hash": hashlib.sha256(body).hexdigest(),
        }
        canonical = json.dumps(assertion, sort_keys=True, separators=(",", ":")).encode()
        assertion["signature"] = hmac.new(self._key, canonical, hashlib.sha256).hexdigest()
        try:
            async with asyncio.timeout(5), httpx.AsyncClient(follow_redirects=False) as client:
                response = await client.post(
                    self._endpoint, content=body,
                    headers={"Content-Type": "application/json",
                             "X-Ordelo-Peer-Assertion": json.dumps(assertion, separators=(",", ":"))},
                )
                response.raise_for_status()
                result = response.json()
                return result if isinstance(result, dict) else {}
        except (httpx.HTTPError, ValueError, TimeoutError) as exc:
            logger.warning("ordelo_wa: saved address command unavailable error_type={}", type(exc).__name__)
            return {}

    async def claim(self, sender: str, token: str) -> str | None:
        """Redeem a challenge supplied out of band by the peer graph."""
        digest = hashlib.sha256(token.encode()).hexdigest()
        result = await self._command("profile.return.challenge.claim", sender, "challenge_digest", digest)
        code = result.get("code")
        if result.get("result") == "claimed" and isinstance(code, str) and re.fullmatch(r"[0-9]{6}", code):
            return code
        return None
