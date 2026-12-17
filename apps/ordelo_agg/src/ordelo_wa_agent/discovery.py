"""Bounded storefront reads for Ordelo's shopping conversation."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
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
    instant: datetime | None = None
    local_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    mode: Literal["delivery", "collection"] | None = None


class CatalogueTown(BaseModel):
    town_slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=80)
    display_name: str = Field(min_length=1, max_length=80)


class MenuTownResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["matched", "outside_coverage", "unknown_postcode", "unavailable"]
    town: CatalogueTown | None = None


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

    async def resolve_menu_town(self, *, postcode: str | None, pin: object | None) -> MenuTownResult:
        """Only the storefront chooses the town. A pin takes precedence over a suggested postcode."""
        body = ({"pin": {"lat": getattr(pin, "latitude", None), "lon": getattr(pin, "longitude", None)}}
                if pin is not None else {"postcode": postcode})
        try:
            async with asyncio.timeout(6):
                origin = (await self._storefront_base()).rstrip("/")
                self._validate_origin(origin)
                async with httpx.AsyncClient(base_url=origin, follow_redirects=False) as client:
                    raw = await self._read(client, "POST", "/api/web/menu-town", json=body)
                    result = MenuTownResult.model_validate(raw)
                    if (result.status == "matched") == (result.town is not None):
                        return result
        except (httpx.HTTPError, ValueError, TimeoutError):
            pass
        return MenuTownResult(status="unavailable")

    async def shopping_town(self, value: str) -> CatalogueTown | None:
        """Resolve a town and verify it has a storefront listing from the same catalogue."""
        async with asyncio.timeout(6):
            origin = (await self._storefront_base()).rstrip("/")
            self._validate_origin(origin)
            async with httpx.AsyncClient(base_url=origin, follow_redirects=False) as client:
                catalogue = await self._catalogue(client)
        if isinstance(catalogue, dict):
            return None
        town = self._match_town(catalogue, value)
        if town and any(branch.town_slug == town.town_slug for branch in catalogue.restaurants):
            return town
        return None

    @staticmethod
    def _match_town(catalogue: Catalogue, value: str) -> CatalogueTown | None:
        wanted = value.strip().casefold()
        matches = [town for town in catalogue.towns
                   if wanted in {town.town_slug.casefold(), town.display_name.casefold()}]
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def _words(value: str) -> tuple[str, ...]:
        """Lower-case words of a name: '&' reads as 'and', punctuation is dropped, and so is a leading 'the'."""
        words = re.sub(r"[^a-z0-9]+", " ", value.casefold().replace("&", " and ")).split()
        return tuple(words[1:] if words[:1] == ["the"] and len(words) > 1 else words)

    @classmethod
    def _match_restaurant(cls, branches: list, value: str, towns: list) -> list:
        """Branches named by value, loosest rule last: exact code, slug, name or alias; the same words ignoring case,
        punctuation and a leading 'the'; then every word of value appearing in one name or alias (so 'strikers' finds
        'Strikers Sports Bar' and 'chai place' finds 'The Chai Place'). A town name the customer adds is ignored.
        Several different branches from one rule are left to the caller to report as ambiguous."""
        wanted = value.strip().casefold()

        def labels(branch):
            return (branch.rest_ref, branch.restaurant_slug, branch.display_name, *branch.aliases)

        exact = [branch for branch in branches if wanted in {label.casefold() for label in labels(branch)}]
        if exact:
            return exact
        town_words = {word for town in towns for word in cls._words(f"{town.town_slug} {town.display_name}")}
        words = cls._words(value)
        words = tuple(word for word in words if word not in town_words)  # only a town name: not a restaurant
        if not words or len("".join(words)) < 3:
            return []
        same = [branch for branch in branches
                if any(tuple(w for w in cls._words(label) if w not in town_words) == words for label in labels(branch))]
        if same:
            return same
        return [branch for branch in branches
                if any(set(words) <= set(cls._words(label)) for label in labels(branch))]

    async def _catalogue(self, client) -> Catalogue | dict:
        raw = await self._read(client, "GET", "/api/web/catalogue")
        return raw if "error" in raw else Catalogue.model_validate(raw)

    @staticmethod
    def _validate_origin(origin: str) -> None:
        parts = urlsplit(origin)
        if (
            parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.path or parts.query or parts.fragment
        ):
            raise ValueError("Invalid discovery configuration")

    async def _lookup(self, client, choice: DiscoveryChoice, postcode: str | None) -> dict:
        catalogue = await self._catalogue(client)
        if isinstance(catalogue, dict):
            return catalogue
        if choice.operation == "list_towns":
            return {"towns": [town.model_dump() for town in catalogue.towns]}
        town = (choice.town_slug or "").strip().casefold()
        if town:
            match = self._match_town(catalogue, town)
            if not match:
                return {"error": "unknown_town"}
            branches = [branch for branch in catalogue.restaurants if branch.town_slug == match.town_slug]
        elif choice.operation in {"eligibility", "opening_hours"} or (choice.operation == "search_menu" and choice.rest_ref):
            branches = catalogue.restaurants
        else:
            return {"error": "unknown_town"}
        if choice.operation == "restaurants_in_town":
            return {"restaurants": [branch.model_dump() for branch in branches]}
        if choice.rest_ref:
            branches = self._match_restaurant(branches, choice.rest_ref, catalogue.towns)
            if len(branches) != 1:
                # A branch reference can appear more than once in the catalogue
                # for different town pages. Keep name collisions across branches.
                unique = {(branch.rest_ref, branch.menu_id): branch for branch in branches}
                if len(unique) != 1:
                    return {"error": "ambiguous_restaurant" if branches else "unknown_restaurant"}
                branches = list(unique.values())
        if choice.operation == "search_menu":
            return await self._search(client, branches, choice.query)
        if choice.operation == "opening_hours":
            if len(branches) != 1 or choice.local_date is None:
                return {"error": "unknown_restaurant"}
            params = {"date": choice.local_date.isoformat()}
            if choice.instant is not None:
                params["instant"] = choice.instant.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            elif choice.local_time:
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
