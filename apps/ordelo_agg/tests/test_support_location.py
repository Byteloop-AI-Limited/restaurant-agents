"""Rider-location support tool tests: scope, RPC outcomes, and in-turn pin delivery.
  Functions/Classes
    . LocationProgress, FakeLocationClient
  Key Functions:
    . test_pin_is_quoted_and_finished_once - verifies the in-turn claim/send/finish contract
"""

from types import SimpleNamespace

import pytest

from ordelo_wa_agent.send import ThreadedSender
from ordelo_wa_agent.support_tools import rider_location


PHONE = "447700900123"
ORDER = "BNAT-ABCD-12"
OTHER = "SFCS-WXYZ-99"
TICKET = "a4b21a16-929e-4eeb-bb2e-36cb89b85f3b"
CLAIM = {
    "result": "claimed", "ticket": TICKET, "destination": PHONE, "order_number": ORDER,
    "latitude": 51.4, "longitude": -0.1, "source": "telegram_current",
    "observed_at": "2026-12-14T12:47:00Z",
}


class LocationProgress:
    def __init__(self, request):
        self.request = request
        self.calls = []
        self.finish = []

    async def rpc(self, name, **kwargs):
        self.calls.append((name, kwargs))
        if name == "ordelo_wa_rider_location_request":
            return self.request
        if name == "ordelo_wa_rider_location_claim":
            return CLAIM
        if name == "ordelo_wa_rider_location_finish":
            self.finish.append(kwargs)
            return {"result": "delivered" if kwargs["p_sent"] else "send_failed"}
        raise AssertionError(name)


class FakeLocationClient:
    def __init__(self, error=None):
        self.sent = []
        self.error = error

    async def send_location(self, **kwargs):
        self.sent.append(kwargs)
        if self.error:
            raise self.error
        return SimpleNamespace(id="wamid.pin")


def sender(client):
    return ThreadedSender(client, {}, default_quote="wamid.receipt")


@pytest.mark.parametrize("rpc", [
    {"result": "prompt"}, {"result": "waiting"}, {"result": "replay"}, {"result": "not_picked_up"},
    {"result": "not_inflight"}, {"result": "no_access"}, {"result": "not_delivery"}, {"result": "invalid"},
])
async def test_non_pin_rpc_results_map_plainly(rpc):
    progress = LocationProgress(rpc)
    result = await rider_location(progress, PHONE, "wamid.inbound", ORDER, linked={ORDER}, selected=None,
                                  tracked=ORDER, location_sender=sender(FakeLocationClient()))
    assert result == rpc


async def test_order_scope_prefers_named_then_selected_then_tracked():
    progress = LocationProgress({"result": "waiting"})
    await rider_location(progress, PHONE, "m1", None, linked={ORDER, OTHER}, selected=OTHER, tracked=ORDER,
                         location_sender=sender(FakeLocationClient()))
    assert progress.calls[0][1]["p_order_number"] == OTHER
    result = await rider_location(progress, PHONE, "m1", "unknown", linked={ORDER}, selected=None, tracked=ORDER,
                                  location_sender=sender(FakeLocationClient()))
    assert result == {"result": "no_access"}


async def test_pin_is_quoted_and_finished_once():
    progress = LocationProgress({"result": "pin", "ticket": TICKET})
    client = FakeLocationClient()
    result = await rider_location(progress, PHONE, "wamid.inbound", ORDER, linked={ORDER}, selected=None,
                                  tracked=ORDER, location_sender=sender(client))
    assert result == {"result": "pin_sent", "taken_at": "12:47", "kind": "rider"}
    assert client.sent == [{"to": PHONE, "latitude": 51.4, "longitude": -0.1, "name": "Rider's location at 12:47",
                            "address": None, "reply_to_message_id": "wamid.receipt"}]
    assert progress.finish == [{"p_ticket": TICKET, "p_sent": True}]


async def test_send_exception_is_finished_false_without_retry():
    progress = LocationProgress({"result": "pin", "ticket": TICKET})
    client = FakeLocationClient(RuntimeError("provider"))
    result = await rider_location(progress, PHONE, "wamid.inbound", ORDER, linked={ORDER}, selected=None,
                                  tracked=ORDER, location_sender=sender(client))
    assert result == {"result": "error"} and len(client.sent) == 1
    assert progress.finish == [{"p_ticket": TICKET, "p_sent": False}]


async def test_limit_reached_delivers_its_ticket_and_reports_the_cap():
    progress = LocationProgress({"result": "limit_reached", "ticket": TICKET})
    result = await rider_location(progress, PHONE, "wamid.inbound", ORDER, linked={ORDER}, selected=None,
                                  tracked=ORDER, location_sender=sender(FakeLocationClient()))
    assert result == {"result": "limit_reached", "pin_sent": True, "taken_at": "12:47"}


async def test_threaded_sender_location_uses_default_receipt_quote_and_marks_attempt():
    client = FakeLocationClient()
    threaded = sender(client)
    await threaded.send_location(to=PHONE, latitude=51.4, longitude=-0.1, name="Pin", address=None)
    assert threaded.attempted and threaded.returned
    assert client.sent[0]["reply_to_message_id"] == "wamid.receipt"
