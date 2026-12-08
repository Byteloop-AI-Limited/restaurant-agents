"""Deterministic peer timing without a service clock or a live orders database."""

from datetime import UTC, date, datetime, timedelta

import pytest

from ordelo_wa_agent.timing import order_timing, resolve_london_time, uk_time


NOW = datetime(2026, 7, 6, 22, 50, tzinfo=UTC)


@pytest.mark.parametrize(("schedule", "expected"), [
    ({}, (date(2026, 7, 6), None)),
    ({"day": "now"}, (date(2026, 7, 6), "23:50")),
    ({"in_minutes": 40}, (date(2026, 7, 7), "00:30")),
    ({"day": "today", "local_time": "09:15"}, (date(2026, 7, 6), "09:15")),
    ({"day": "tomorrow", "local_time": "00:30"}, (date(2026, 7, 7), "00:30")),
    ({"day": "Monday"}, (date(2026, 7, 6), None)),
    ({"day": "Sunday"}, (date(2026, 7, 12), None)),
    ({"day": "2026-12-25"}, (date(2026, 12, 25), None)),
    ({"day": date(2026, 12, 25)}, (date(2026, 12, 25), None)),
])
def test_resolve_london_time(schedule, expected):
    assert resolve_london_time(NOW, **schedule) == expected


@pytest.mark.parametrize(("now", "minutes", "expected_day", "expected_time"), [
    (datetime(2026, 3, 29, 0, 50, tzinfo=UTC), 20, date(2026, 3, 29), "02:10"),
    (datetime(2026, 10, 25, 0, 10, tzinfo=UTC), 20, date(2026, 10, 25), "01:30"),
    (datetime(2026, 10, 25, 0, 50, tzinfo=UTC), 40, date(2026, 10, 25), "01:30"),
])
def test_relative_clock_resolves_by_instant_across_dst(now, minutes, expected_day, expected_time):
    assert resolve_london_time(now, in_minutes=minutes) == (expected_day, expected_time)


@pytest.mark.parametrize(("schedule", "message"), [
    ({"day": "2026-03-29", "local_time": "01:40"}, "does not occur"),
    ({"day": "2026-10-25", "local_time": "01:40"}, "occurs twice"),
    ({"day": "2026-02-30"}, "valid calendar date"),
    ({"day": "laterish"}, "weekday"),
    ({"local_time": "24:10"}, "HH:MM"),
    ({"day": "now", "local_time": "10:00"}, "either a relative time"),
    ({"day": "tomorrow", "in_minutes": 10}, "either a relative time"),
    ({"in_minutes": -1}, "non-negative"),
])
def test_invalid_or_ambiguous_hours_inputs(schedule, message):
    with pytest.raises(ValueError, match=message):
        resolve_london_time(NOW, **schedule)


def test_naive_runtime_clock_fails():
    with pytest.raises(ValueError, match="aware"):
        resolve_london_time(NOW.replace(tzinfo=None))
    with pytest.raises(ValueError, match="aware"):
        order_timing({}, NOW.replace(tzinfo=None))


@pytest.mark.parametrize(("state", "collection", "pickup", "kind", "countdown_key", "count"), [
    ("preparing", True, "2026-07-07T00:10:00+01:00", "collection", "minutes_until_collection", 20),
    ("looking_for_rider", False, "2026-07-07T00:10:01+01:00", "restaurant_pickup",
     "minutes_until_restaurant_pickup", 21),
    ("rider_assigned", False, "2026-07-06T22:50:00Z", "restaurant_pickup", "minutes_until_restaurant_pickup", 0),
])
def test_pickup_timing_uses_mode_latest_instant_and_london_date(state, collection, pickup, kind, countdown_key, count):
    row = {"state": state, "collection": collection, "timing": {"pickup_at": pickup}}
    facts = order_timing(row, NOW)
    assert facts["pickup_estimate_kind"] == kind and facts[countdown_key] == count
    assert facts["pickup_estimate_status"] == ("upcoming" if count else "due_now")
    if count:
        assert facts["pickup_at"] == "00:10 UK time tomorrow"
    if collection:
        assert "arrival_eta_available" not in facts
    else:
        assert facts["arrival_eta_available"] is False


def test_redispatch_stale_transit_and_revised_pickup_use_current_milestone():
    row = {
        "state": "looking_for_rider", "collection": False, "rider_changed": True,
        "timing": {"pickup_at": "2026-07-06T22:45:00Z", "delivered_at": "2026-07-06T22:49:00Z"},
    }
    assert order_timing(row, NOW) == {
        "pickup_at": "23:45 UK time", "pickup_estimate_kind": "restaurant_pickup",
        "pickup_estimate_status": "passed", "arrival_eta_available": False,
    }
    row["timing"]["pickup_at"] = "2026-07-06T23:00:00Z"
    assert order_timing(row, NOW)["minutes_until_restaurant_pickup"] == 10
    assert order_timing({**row, "state": "on_its_way"}, NOW) == {"arrival_eta_available": False}


def test_reported_pickup_estimate_is_not_reused_as_arrival_eta_after_dispatch():
    now = datetime(2026, 12, 8, 0, 42, tzinfo=UTC)
    row = {"state": "rider_assigned", "collection": False, "timing": {
        "placed_at": "2026-12-08T00:38:00Z", "pickup_at": "2026-12-08T01:08:00Z",
    }}
    assert order_timing(row, now)["minutes_until_restaurant_pickup"] == 26
    assert order_timing({**row, "state": "on_its_way"}, now) == {
        "placed_at": "00:38 UK time", "elapsed_since_placement_minutes": 4,
        "arrival_eta_available": False,
    }


@pytest.mark.parametrize(("state", "authorised", "captured"), [
    ("awaiting_payment", None, None),
    ("waiting_for_restaurant", "22:20", None),
    ("accepted", "22:20", "22:30"),
])
def test_payment_and_placement_evidence_stay_distinct(state, authorised, captured):
    raw = {
        "placed_at": "2026-07-06T22:10:00+00:00",
        "payment_authorised_at": f"2026-07-06T{authorised}:00Z" if authorised else None,
        "payment_captured_at": f"2026-07-06T{captured}:00Z" if captured else None,
    }
    facts = order_timing({"state": state, "collection": False, "timing": raw}, NOW)
    assert facts["placed_at"] == "23:10 UK time"
    assert facts["elapsed_since_placement_minutes"] == 40
    assert facts.get("elapsed_since_payment_authorisation_minutes") == (30 if authorised else None)
    assert facts.get("elapsed_since_payment_capture_minutes") == (20 if captured else None)
    assert facts.get("payment_authorised_at") == ("23:20 UK time" if authorised else None)
    assert facts.get("payment_captured_at") == ("23:30 UK time" if captured else None)


@pytest.mark.parametrize(("state", "collection", "completion_key"), [
    ("delivered", False, "delivered_at"),
    ("collected", True, "collected_at"),
])
def test_completion_duration_uses_the_correct_terminal_instant(state, collection, completion_key):
    row = {"state": state, "collection": collection, "timing": {
        "placed_at": "2026-10-25T01:20:00+01:00", "delivered_at": "2026-10-25T01:20:00+00:00",
        "collected_at": "2026-10-25T01:20:00+00:00", "ready_at": "2026-10-25T01:25:00+01:00",
    }}
    facts = order_timing(row, datetime(2026, 10, 25, 2, tzinfo=UTC))
    assert facts["placed_at"] == "01:20 UK time"
    assert facts[completion_key] == "01:20 UK time"
    assert facts["elapsed_to_completion_minutes"] == 60
    assert facts.get("ready_at") == ("01:25 UK time" if collection else None)
    assert {"delivered_at", "collected_at"} & facts.keys() == {completion_key}
    assert "elapsed_since_placement_minutes" not in facts


def test_ready_does_not_imply_collected_and_cancelled_estimate_is_hidden():
    row = {"state": "ready_for_collection", "collection": True, "timing": {
        "placed_at": "2026-07-06T22:15:00Z", "ready_at": "2026-07-06T22:35:00Z",
        "pickup_at": "2026-07-06T22:40:00Z", "collected_at": "2026-07-06T22:45:00Z",
    }}
    assert order_timing(row, NOW) == {
        "placed_at": "23:15 UK time", "ready_at": "23:35 UK time",
        "elapsed_since_placement_minutes": 35,
    }
    assert order_timing({**row, "state": "cancelled"}, NOW) == {"placed_at": "23:15 UK time"}


@pytest.mark.parametrize("bad_value", [
    "22:15", "2026-07-06T22:15:00", "2026-07-06T22:99:00+00:00", [], 50,
    datetime(2026, 7, 6, 22, 15),
])
def test_malformed_or_naive_timestamps_are_omitted(bad_value):
    assert order_timing({"state": "preparing", "collection": True, "timing": {
        "placed_at": bad_value, "pickup_at": bad_value, "payment_captured_at": bad_value,
    }}, NOW) == {}


def test_impossible_durations_are_omitted():
    row = {"state": "delivered", "collection": False, "timing": {
        "placed_at": NOW - timedelta(minutes=20),
        "delivered_at": NOW - timedelta(minutes=21),
        "payment_captured_at": NOW + timedelta(minutes=1),
    }}
    assert order_timing(row, NOW) == {"placed_at": "23:30 UK time"}
    row["timing"]["placed_at"] = NOW + timedelta(minutes=5)
    assert order_timing({**row, "state": "preparing"}, NOW) == {"arrival_eta_available": False}


@pytest.mark.parametrize(("instant", "expected"), [
    (datetime(2026, 7, 6, 22, 55, tzinfo=UTC), "23:55 UK time"),
    (datetime(2026, 7, 6, 23, 5, tzinfo=UTC), "00:05 UK time tomorrow"),
    (datetime(2026, 7, 5, 22, 0, tzinfo=UTC), "23:00 UK time yesterday"),
    (datetime(2026, 7, 9, 11, 0, tzinfo=UTC), "12:00 UK time on Thu 9 Jul"),
    (datetime(2026, 12, 8, 9, 42, tzinfo=UTC), "09:42 UK time on Tue 8 Dec"),
])
def test_one_customer_time_format_adds_the_day_only_when_not_today(instant, expected):
    assert uk_time(instant, NOW) == expected
