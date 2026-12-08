"""ordelo_agg test setup: order-event wakes claim at once (progress.EVENT_SETTLE is 0 under test)."""

import pytest


@pytest.fixture(autouse=True)
def _no_event_settle(monkeypatch):
    monkeypatch.setattr("ordelo_wa_agent.progress.EVENT_SETTLE", 0)
