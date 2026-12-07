"""S6: a location pin's postcode, via postcodes.io (free, no key; the storefront already uses it).

Only the coordinates leave Ordelo; they and the postcode are never logged. Anything outside Great Britain's
rough bounds, an empty result or a provider error gives None, and the customer gets the plain link.
"""

import re
from typing import Any, Callable

import httpx

POSTCODE = re.compile(r"^[A-Z]{1,2}[0-9][A-Z0-9]? [0-9][A-Z]{2}$")
URL = "https://api.postcodes.io/postcodes"


async def postcode_for(lat: Any, lon: Any, *, client_factory: Callable[..., Any] = httpx.AsyncClient) -> str | None:
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if not (49.0 <= lat <= 61.0 and -9.0 <= lon <= 3.0):
        return None
    try:
        async with client_factory(timeout=5.0) as client:
            response = await client.get(URL, params={"lon": lon, "lat": lat, "limit": 1, "radius": 300})
            response.raise_for_status()
            result = response.json().get("result") or []
    except Exception:
        return None
    postcode = str((result[0] or {}).get("postcode") or "").upper().strip() if result else ""
    return postcode if POSTCODE.match(postcode) else None
