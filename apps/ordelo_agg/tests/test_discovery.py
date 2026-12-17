"""Public storefront reads used by the peer's lookup tools."""

import json
from unittest.mock import AsyncMock

import httpx
import pytest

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


ORPINGTON = {
    "towns": [{"town_slug": "orpington", "display_name": "Orpington"}],
    "restaurants": [
        {"menu_id": m, "rest_ref": r, "restaurant_slug": r.lower(), "display_name": n, "town_slug": "orpington",
         "aliases": a, "listing_state": "listed"}
        for m, r, n, a in [("strk", "STRK", "Strikers Sports Bar", []), ("chai", "CHAI", "The Chai Place", []),
                           ("crdo", "CRDO", "Crispy Dosa Orpington", []), ("bnat", "BNAT", "Burger Nation", []),
                           ("crms", "CRMS", "Creams Orpington", ["creams"])]
    ],
}


@pytest.mark.parametrize("name, town, menu_id", [
    ("strikers", None, "strk"), ("Strikers", "orpington", "strk"), ("chai place", None, "chai"),
    ("Chai Place", "Orpington", "chai"), ("the chai place", None, "chai"), ("crispy dosa", None, "crdo"),
    ("Crispy Dosa, Orpington", None, "crdo"), ("Creams", None, "crms"), ("STRK", None, "strk"),
    ("Strikers Sports Bar", None, "strk"), ("burger nation orpington", None, "bnat"),
])
async def test_loose_restaurant_names_find_the_one_branch(monkeypatch, name, town, menu_id):
    """Customers say 'strikers' or 'chai place', not the listed 'Strikers Sports Bar' or 'The Chai Place'."""
    async def handle(request):
        if request.url.path == "/api/web/catalogue":
            return httpx.Response(200, json=ORPINGTON)
        return httpx.Response(200, json={"menu": request.url.path.rsplit("/", 1)[-1]})

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(handle)))
    discovery = DiscoveryClient(AsyncMock(return_value="https://store.example"))
    hours = await discovery.read(DiscoveryChoice(operation="opening_hours", rest_ref=name, town_slug=town,
                                                 local_date="2026-12-15"))
    assert hours == {"menu": menu_id}


@pytest.mark.parametrize("name, error", [
    ("orpington", "unknown_restaurant"), ("pizza palace", "unknown_restaurant"), ("ch", "unknown_restaurant"),
])
async def test_unclear_names_are_not_guessed(monkeypatch, name, error):
    async def handle(request):
        return httpx.Response(200, json=ORPINGTON)

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(handle)))
    discovery = DiscoveryClient(AsyncMock(return_value="https://store.example"))
    result = await discovery.read(DiscoveryChoice(operation="opening_hours", rest_ref=name, local_date="2026-12-15"))
    assert result == {"error": error}


def test_a_shared_word_is_ambiguous_not_a_guess():
    catalogue = {**ORPINGTON, "restaurants": [*ORPINGTON["restaurants"], {
        **ORPINGTON["restaurants"][0], "menu_id": "strk2", "rest_ref": "STPZ", "display_name": "Strikers Pizza"}]}
    from ordelo_wa_agent.discovery import Catalogue
    parsed = Catalogue.model_validate(catalogue)
    assert len(DiscoveryClient._match_restaurant(parsed.restaurants, "strikers", parsed.towns)) == 2


def test_prompt_retries_unknown_restaurants_from_the_town_list_instead_of_asking_for_a_town():
    from ordelo_wa_agent.graph import PROMPT
    text = " ".join(PROMPT.split())
    assert "never ask for one just to look up a restaurant" in text
    assert "unknown_restaurant or ambiguous_restaurant, call restaurants_in_town" in text
    assert "Never say a restaurant isn't listed without checking restaurants_in_town" in text
    assert "open order only when they ask about orders" in text


@pytest.mark.parametrize("reply,expected", [
    ({"status": "matched", "town": {"town_slug": "orpington", "display_name": "Orpington"}}, "matched"),
    ({"status": "matched", "town": {"town_slug": "../outside", "display_name": "invalid"}}, "unavailable"),
    ({"status": "matched"}, "unavailable"),
    ({"status": "outside_coverage"}, "outside_coverage"),
    ({"status": "unknown_postcode"}, "unknown_postcode"),
])
async def test_menu_town_contract(monkeypatch, reply, expected):
    async def handle(request):
        assert request.method == "POST" and request.url.path == "/api/web/menu-town"
        assert not request.url.query
        assert json.loads(request.content) == {"postcode": "BR6 6DN"}
        return httpx.Response(200, json=reply)

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(handle)))
    discovery = DiscoveryClient(AsyncMock(return_value="https://store.example"))
    assert (await discovery.resolve_menu_town(postcode="BR6 6DN", pin=None)).status == expected
