"""GET /internal/activity on the Ordelo WhatsApp peer, read by OrdeloAgent's fly_idle_suspend().
  . The payload has every field the SQL reads, and polling never rewinds the idle clock
  . Work behind the eager wake, stale and webhook routes keeps the peer busy until it finishes
"""

import asyncio
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from restaurant_agent_runtime.watomation import activity

from test_app import PHONE, build


@pytest.fixture(autouse=True)
def _reset_activity():
    activity.reset()
    yield
    activity.reset()


def test_idle_payload_and_polling_do_not_reset_the_clock(monkeypatch):
    app, _wa = build()
    with TestClient(app) as client:
        monkeypatch.setattr(activity, "_last_activity_at", activity._last_activity_at - 4000)
        client.get("/healthz")
        client.get("/internal/activity")
        body = client.get("/internal/activity").json()
        assert body["idle_seconds"] >= 4000
        assert (body["active_requests"], body["active_jobs"], body["active_agent_runs"]) == (0, 0, 0)
        assert body["draining"] is False
        client.get("/identity")
        assert client.get("/internal/activity").json()["idle_seconds"] < 4000


@pytest.mark.parametrize("path,header,method", [
    ("/order-event-wake", "X-Ordelo-Event", "order_event"),
    ("/rider-location-wake", "X-Ordelo-Location", "rider_location"),
])
def test_background_wake_is_busy_until_it_finishes(monkeypatch, path, header, method):
    seen = []

    async def work(self, ticket, runner):
        await asyncio.sleep(0)
        seen.append(activity.snapshot()["active_requests"])

    monkeypatch.setattr(f"ordelo_wa_agent.progress.Progress.{method}", work)
    app, _wa = build()
    with TestClient(app) as client:
        assert client.post(path, headers={header: str(uuid4())}).status_code == 204
    assert seen == [1] and activity.is_quiet()


def test_stale_thread_run_is_busy_until_it_finishes():
    seen = []

    async def stale_turn(*_):
        await asyncio.sleep(0)
        seen.append(activity.snapshot()["active_requests"])

    app, _wa = build()
    app.state.ordelo_wa_runtime.runner.stale_turn = stale_turn
    with TestClient(app) as client:
        response = client.post("/thread-hooks/ORDELO_WA/terminate-stale-active-threads", json={
            "job_run_id": str(uuid4()), "threads": [{"thread_id": f"ORDELO_WA-{uuid4()}", "recipient": PHONE}]})
    assert response.status_code == 202 and response.json()["queued_count"] == 1
    assert seen == [1] and activity.is_quiet()


def test_whatsapp_webhook_turn_is_busy_until_it_finishes():
    """The real PyWa client awaits its handlers inside the webhook request, so a customer turn is counted."""
    from pywa_async import WhatsApp

    seen = []

    def wa_factory(_settings, app):
        return WhatsApp(phone_id="1001", token="t", server=app, verify_token="v", validate_updates=False)

    app, _wa = build(wa_factory=wa_factory)

    async def customer_turn(*_, **__):
        await asyncio.sleep(0)
        seen.append(activity.snapshot()["active_requests"])

    app.state.ordelo_wa_runtime.runner.customer_turn = customer_turn
    update = {"object": "whatsapp_business_account", "entry": [{"id": "biz", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"display_phone_number": "1", "phone_number_id": "1001"},
        "contacts": [{"profile": {"name": "Priya"}, "wa_id": PHONE}],
        "messages": [{"from": PHONE, "id": "wamid.activity", "timestamp": "1798624436", "type": "text",
                      "text": {"body": "hi"}}]}}]}]}
    with TestClient(app) as client:
        assert client.post("/", json=update, headers={"X-Hub-Signature-256": "sha256=unchecked"}).status_code == 200
    assert seen == [1] and activity.is_quiet()
