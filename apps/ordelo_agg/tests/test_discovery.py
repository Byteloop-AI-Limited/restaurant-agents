"""Public storefront reads used by the peer's lookup tools."""

import json
from unittest.mock import AsyncMock

import httpx

from ordelo_wa_agent.discovery import DiscoveryChoice, DiscoveryClient


async def test_public_discovery_uses_catalogue_and_one_public_read_per_branch(monkeypatch):
    calls = []

    async def handle(request):
        calls.append(request)
        assert "authorization" not in request.headers
        assert "x-ordelo-peer-discovery-key" not in request.headers
        if request.url.path == "/api/web/catalogue":
            return httpx.Response(200, json={
                "towns": [{"town_slug": "orpington", "display_name": "Orpington"}],
                "restaurants": [{
                    "menu_id": "strikers-menu", "rest_ref": "STRK", "restaurant_slug": "strk",
                    "display_name": "Strikers", "town_slug": "orpington", "aliases": [],
                    "listing_state": "listed",
                }],
            })
        if request.url.path == "/api/menu":
            assert request.method == "POST" and dict(request.url.params) == {"view": "available"}
            assert json.loads(request.content) == {"restaurant": "strikers-menu", "query": "chicken"}
            return httpx.Response(200, json={"items": [{"title": "Chicken wrap", "menu_price_pence": 650}]})
        if request.url.path == "/api/web/eligibility":
            assert request.method == "POST" and request.url.params["view"] == "availability"
            assert "BR6" not in str(request.url)
            return httpx.Response(200, json={"restaurants": [{"rest_ref": "STRK", "status": "deliverable"}]})
        raise AssertionError(request.url)

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(handle)))
    discovery = DiscoveryClient(AsyncMock(return_value="https://store.example"))
    search = await discovery.read(DiscoveryChoice(operation="search_menu", town_slug="Orpington", query="chicken"))
    assert search == {"status": "ok", "items": [{
        "title": "Chicken wrap", "menu_price_pence": 650, "rest_ref": "STRK", "restaurant_name": "Strikers",
    }]}
    covers = await discovery.read(DiscoveryChoice(operation="eligibility", mode="delivery"), postcode="BR6 6DN")
    assert covers == {"restaurants": [{"rest_ref": "STRK", "display_name": "Strikers", "status": "deliverable"}]}
    assert [req.url.path for req in calls] == ["/api/web/catalogue", "/api/menu", "/api/web/catalogue", "/api/web/eligibility"]


async def test_known_restaurant_needs_one_catalogue_read_and_no_town(monkeypatch):
    calls = []

    async def handle(request):
        calls.append(request.url.path)
        if request.url.path == "/api/web/catalogue":
            return httpx.Response(200, json={
                "towns": [{"town_slug": "orpington", "display_name": "Orpington"},
                          {"town_slug": "salisbury", "display_name": "Salisbury"}],
                "restaurants": [{
                    "menu_id": "bnat-menu", "rest_ref": "BNAT", "restaurant_slug": "burger-nation",
                    "display_name": "Burger Nation", "town_slug": "salisbury", "aliases": [], "listing_state": "listed",
                }],
            })
        if request.url.path == "/api/restaurant-hours/bnat-menu":
            return httpx.Response(200, json={"open_at": "17:30"})
        if request.url.path == "/api/menu":
            return httpx.Response(200, json={"items": [{"title": "Smash burger"}]})
        raise AssertionError(request.url)

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(handle)))
    discovery = DiscoveryClient(AsyncMock(return_value="https://store.example"))
    hours = await discovery.read(DiscoveryChoice(operation="opening_hours", rest_ref="Burger Nation",
                                                 local_date="2026-12-08"))
    assert hours == {"open_at": "17:30"}
    menu = await discovery.read(DiscoveryChoice(operation="search_menu", rest_ref="BNAT", query="burger"))
    assert menu["status"] == "ok" and menu["items"][0]["restaurant_name"] == "Burger Nation"
    assert calls == ["/api/web/catalogue", "/api/restaurant-hours/bnat-menu", "/api/web/catalogue", "/api/menu"]
