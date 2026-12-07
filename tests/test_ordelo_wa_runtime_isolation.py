"""S0.1: existing restaurant runtimes versus the ORDELO_WA peer app.

Passing tests pin today's isolation. Tests marked ``owed`` state fences that
must exist before the first ORDELO_WA thread is written; they are
``xfail(strict=True)`` so they turn red once the fence lands.
"""

import uuid

import pytest
from fastapi.testclient import TestClient

from restaurant_agent_runtime import RestaurantIdentity
from restaurant_agent_runtime.services.operational_lookup_cache import (
    CACHE_RESET_APP_REFS,
    PROJECT_RESTAURANT_APP_REFS,
    OperationalLookupCache,
)
from tests import test_runtime_isolation as iso
from tests.services.test_operational_lookup_cache import FakeDatabaseClient

PEER_THREAD = f"ORDELO_WA-{uuid.UUID('0b5d6f0e-3c1a-4b8e-9f2d-7a6c5e4d3b21')}"
SAME_PHONE = "447400000000"

class RecordingGraphAdapter(iso.FakeGraphAdapter):
    async def debug_state_by_thread(self, thread_id: str, full_state: bool = False):
        self.calls.append(("debug_state_by_thread", thread_id))
        return await super().debug_state_by_thread(thread_id, full_state)


@pytest.fixture
def build(monkeypatch):
    monkeypatch.setattr(iso, "FakeGraphAdapter", RecordingGraphAdapter)
    return iso._build_test_app


# --- lookup cache: restaurant runtimes never read the peer key ---------------


def test_ordelo_wa_is_not_a_known_app_ref():
    assert "ORDELO_WA" not in PROJECT_RESTAURANT_APP_REFS
    assert "ORDELO_WA" not in CACHE_RESET_APP_REFS


@pytest.mark.parametrize("method", ["get_app_url", "refresh_app_url"])
def test_restaurant_runtime_rejects_the_peer_app_ref_before_reading_config(method):
    client = FakeDatabaseClient({"ORDELO_WA_APP_URL": "https://ordelo-wa.example.test"})
    cache = OperationalLookupCache(rest_ref="SFCS", database_client=client)
    with pytest.raises(ValueError, match="Unsupported application reference"):
        getattr(cache, method)("ordelo_wa")
    assert client.config_reads == []


def test_cache_reset_route_refuses_the_peer_app_ref(build):
    app, created = build(RestaurantIdentity("SFCS", "sfcs"))
    with TestClient(app) as client:
        response = client.post("/internal/cache/reset?scope=operational_config&app_ref=ORDELO_WA")
    assert response.status_code == 404


def test_restaurant_identity_does_not_distinguish_an_app_from_a_restaurant():
    """HAZARD: RestaurantIdentity accepts ORDELO_WA as if it were a restaurant.

    The peer must be composed outside create_restaurant_app (constitution:
    restaurant identity, one bound client, restaurant-prefixed routes).
    """
    identity = RestaurantIdentity(" ordelo_wa ", "ORDELO_WA")
    assert (identity.rest_ref, identity.waba_namespace) == ("ORDELO_WA", "ordelo_wa")


# --- restaurant thread routes -------------------------------------------------


def test_stale_thread_route_for_the_peer_is_404_on_a_restaurant_app(build):
    app, created = build(RestaurantIdentity("SFCS", "sfcs"))
    payload = {"job_run_id": str(uuid.uuid4()), "threads": [{"thread_id": PEER_THREAD, "recipient": SAME_PHONE}]}
    with TestClient(app) as client:
        response = client.post("/thread-hooks/ORDELO_WA/terminate-stale-active-threads", json=payload)
    assert response.status_code == 404
    assert created["adapter"].calls == []


def test_peer_thread_in_a_restaurant_stale_batch_is_rejected_before_graph_call(build):
    app, created = build(RestaurantIdentity("SFCS", "sfcs"))
    payload = {
        "job_run_id": str(uuid.uuid4()),
        "threads": [
            {"thread_id": "SFCS-thread-1", "recipient": SAME_PHONE},
            {"thread_id": PEER_THREAD, "recipient": SAME_PHONE},
        ],
    }
    with TestClient(app) as client:
        response = client.post("/thread-hooks/SFCS/terminate-stale-active-threads", json=payload)
    assert response.status_code == 400
    assert created["adapter"].calls == []


def test_same_phone_on_two_apps_keeps_clients_and_graphs_separate(build):
    sfcs_app, sfcs = build(RestaurantIdentity("SFCS", "sfcs"))
    bnat_app, bnat = build(RestaurantIdentity("BNAT", "bnat"))

    def stale(client, ref):
        payload = {"job_run_id": str(uuid.uuid4()), "threads": [{"thread_id": f"{ref}-t", "recipient": SAME_PHONE}]}
        return client.post(f"/thread-hooks/{ref}/terminate-stale-active-threads", json=payload)

    with TestClient(sfcs_app) as sfcs_client, TestClient(bnat_app) as bnat_client:
        assert stale(sfcs_client, "SFCS").status_code == 202
        assert stale(bnat_client, "BNAT").status_code == 202

    assert [c[0] for c in sfcs["adapter"].calls] == [SAME_PHONE]
    assert [c[0] for c in bnat["adapter"].calls] == [SAME_PHONE]
    assert sfcs["adapter"].runtime.async_wa_client is sfcs["async_client"]
    assert bnat["adapter"].runtime.async_wa_client is bnat["async_client"]
    assert sfcs["async_client"] is not bnat["async_client"]


# --- S1 fences: exact-ID routes must check stored ownership -----------------


@pytest.mark.parametrize("path", ["/thread-hooks/debug-thread", "/thread-hooks/debug-state-by-thread"])
def test_debug_by_thread_id_refuses_a_peer_thread(build, path):
    app, created = build(RestaurantIdentity("SFCS", "sfcs"))
    with TestClient(app) as client:
        response = client.get(path, params={"thread_id": PEER_THREAD})
    assert response.status_code == 404
    assert created["adapter"].calls == []


def test_hil_system_message_refuses_a_peer_thread_even_with_a_recipient(build):
    """The HIL route runs the restaurant graph by recipient: a peer thread id
    plus the same phone would drive the SFCS conversation instead."""
    app, created = build(RestaurantIdentity("SFCS", "sfcs"))
    with TestClient(app) as client:
        response = client.post(
            "/thread-hooks/hil-system-message",
            json={"thread_id": PEER_THREAD, "recipient": SAME_PHONE, "update_message": "hello"},
        )
    assert response.status_code == 404
    assert created["adapter"].calls == []


def test_debug_by_thread_id_still_serves_the_restaurants_own_threads(build):
    app, created = build(RestaurantIdentity("SFCS", "sfcs"))
    with TestClient(app) as client:
        response = client.get("/thread-hooks/debug-thread", params={"thread_id": "SFCS-thread-1"})
    assert response.status_code == 200
    assert created["adapter"].calls == [("debug_state_by_thread", "SFCS-thread-1")]
