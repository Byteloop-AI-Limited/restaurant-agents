"""Bounded storefront reads for Ordelo's shopping conversation."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field


class DiscoveryChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: Literal["list_towns", "restaurants_in_town", "search_menu", "opening_hours", "eligibility"]
    town_slug: str | None = Field(default=None, max_length=80)
    rest_ref: str | None = Field(default=None, max_length=80)
    query: str | None = Field(default=None, min_length=2, max_length=80)
    local_date: date | None = None
    local_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    mode: Literal["delivery", "collection"] | None = None


class CatalogueTown(BaseModel):
    town_slug: str
    display_name: str


class CatalogueBranch(BaseModel):
    menu_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")
    rest_ref: str = Field(pattern=r"^[A-Z0-9]{4}$")
    restaurant_slug: str
    display_name: str
    town_slug: str
    aliases: list[str]
    listing_state: Literal["listed", "browse_only"]


class Catalogue(BaseModel):
    towns: list[CatalogueTown]
    restaurants: list[CatalogueBranch]


class DiscoveryClient:
    def __init__(self, storefront_base: Callable[[], Awaitable[str]]) -> None:
        self._storefront_base = storefront_base

    @staticmethod
    async def _read(client, method, path, **kwargs) -> dict:
        async with client.stream(method, path, **kwargs) as response:
            if response.status_code not in {200, 400, 404, 422}:
                return {"error": "unavailable"}
            chunks = bytearray()
            async for chunk in response.aiter_bytes():
                chunks.extend(chunk)
                if len(chunks) > 16_384:
                    return {"error": "unavailable"}
        result = json.loads(chunks)
        return result if isinstance(result, dict) else {"error": "unavailable"}

    async def read(self, choice: DiscoveryChoice, *, postcode: str | None = None) -> dict:
        if choice.operation == "eligibility" and choice.mode == "delivery" and not postcode:
            return {"error": "location_required"}
        async with asyncio.timeout(6):
            origin = (await self._storefront_base()).rstrip("/")
            self._validate_origin(origin)
            async with httpx.AsyncClient(base_url=origin, follow_redirects=False) as client:
                return await self._lookup(client, choice, postcode)

    @staticmethod
    def _validate_origin(origin: str) -> None:
        parts = urlsplit(origin)
        if (
            parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.path or parts.query or parts.fragment
        ):
            raise ValueError("Invalid discovery configuration")

    async def _lookup(self, client, choice: DiscoveryChoice, postcode: str | None) -> dict:
        raw = await self._read(client, "GET", "/api/web/catalogue")
        if "error" in raw:
            return raw
        catalogue = Catalogue.model_validate(raw)
        if choice.operation == "list_towns":
            return {"towns": [town.model_dump() for town in catalogue.towns]}
        town = (choice.town_slug or "").strip().casefold()
        if town:
            match = next((entry for entry in catalogue.towns
                          if town in {entry.town_slug.casefold(), entry.display_name.casefold()}), None)
            if not match:
                return {"error": "unknown_town"}
            branches = [branch for branch in catalogue.restaurants if branch.town_slug == match.town_slug]
        elif choice.operation in {"eligibility", "opening_hours"} or (choice.operation == "search_menu" and choice.rest_ref):
            branches = list({branch.rest_ref: branch for branch in catalogue.restaurants}.values())
        else:
            return {"error": "unknown_town"}
        if choice.operation == "restaurants_in_town":
            return {"restaurants": [branch.model_dump() for branch in branches]}
        if choice.rest_ref:
            wanted = choice.rest_ref.strip().casefold()
            branches = [branch for branch in branches if wanted in {
                label.casefold() for label in (branch.rest_ref, branch.restaurant_slug, branch.display_name, *branch.aliases)
            }]
            if len(branches) != 1:
                return {"error": "ambiguous_restaurant" if branches else "unknown_restaurant"}
        if choice.operation == "search_menu":
            return await self._search(client, branches, choice.query)
        if choice.operation == "opening_hours":
            if len(branches) != 1 or choice.local_date is None:
                return {"error": "unknown_restaurant"}
            params = {"date": choice.local_date.isoformat()}
            if choice.local_time:
                params["time"] = choice.local_time
            if choice.mode:
                params["mode"] = choice.mode
            return await self._read(client, "GET", f"/api/restaurant-hours/{branches[0].menu_id}", params=params)
        if choice.operation == "eligibility":
            return await self._eligibility(client, branches, choice.mode, postcode)
        return {"error": "unavailable"}

    async def _search(self, client, branches, query) -> dict:
        if not query:
            return {"error": "unavailable"}

        async def menu(branch):
            try:
                raw = await self._read(client, "POST", "/api/menu", params={"view": "available"},
                                       json={"restaurant": branch.menu_id, "query": query})
            except (httpx.HTTPError, ValueError):
                return None
            items = raw.get("items")
            if not isinstance(items, list):
                return None
            return [
                {**item, "rest_ref": branch.rest_ref, "restaurant_name": branch.display_name}
                for item in items[:5] if isinstance(item, dict)
            ]

        results = await asyncio.gather(*(menu(branch) for branch in branches[:5]))
        complete = [result for result in results if result is not None]
        items = [item for result in complete for item in result][:5]
        status = ("unavailable" if results and not complete else
                  "partial" if len(complete) < len(branches) else "ok" if items else "no_match")
        return {"status": status, "items": items}

    async def _eligibility(self, client, branches, mode, postcode) -> dict:
        if mode not in {"delivery", "collection"}:
            return {"error": "unavailable"}
        refs = [branch.rest_ref for branch in branches if branch.listing_state == "listed"]
        if refs:
            raw = await self._read(
                client, "POST", "/api/web/eligibility", params={"view": "availability"},
                json={"mode": mode, "postcode": postcode, "rest_refs": refs},
            )
            if "error" in raw:
                return raw
            rows = {row.get("rest_ref"): row for row in raw.get("restaurants", []) if isinstance(row, dict)}
        else:
            rows = {}
        results = []
        for branch in branches:
            row = rows.get(branch.rest_ref, {})
            status = row.get("status", "unavailable")
            if branch.listing_state == "browse_only":
                status = "held"
            elif status == "deliverable" and mode == "collection":
                status = "accepting_collection"
            results.append({"rest_ref": branch.rest_ref, "display_name": branch.display_name, "status": status})
        return {"restaurants": results}
