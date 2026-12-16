"""London clock handling and customer-safe timing facts for the Ordelo peer."""

import re
from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from math import ceil, floor
from typing import Literal, TypedDict
from zoneinfo import ZoneInfo


LONDON = ZoneInfo("Europe/London")
WALL_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

PICKUP_ESTIMATE_STATES = {"preparing", "looking_for_rider", "rider_assigned"}
_ACTIVE_STATES = PICKUP_ESTIMATE_STATES | {"awaiting_payment", "waiting_for_restaurant", "accepted", "on_its_way"}


class OrderTiming(TypedDict, total=False):
    placed_at: str
    pickup_at: str
    ready_at: str
    payment_authorised_at: str
    payment_captured_at: str
    delivered_at: str
    collected_at: str
    elapsed_since_placement_minutes: int
    elapsed_since_payment_authorisation_minutes: int
    elapsed_since_payment_capture_minutes: int
    elapsed_to_completion_minutes: int
    minutes_until_collection: int
    minutes_until_restaurant_pickup: int
    pickup_estimate_status: Literal["upcoming", "due_now", "passed"]
    pickup_estimate_kind: Literal["collection", "restaurant_pickup"]
    arrival_eta_available: Literal[False]
    rider_picked_up_at: str
    minutes_since_pickup: int
    long_since_pickup: Literal[True]


# A delivery this long after the approximate pickup, still not delivered, gets an acknowledgement + restaurant contact.
LONG_SINCE_PICKUP_MINUTES = 30


def _as_utc(instant: datetime) -> datetime:
    if instant.utcoffset() is None:
        raise ValueError("An aware turn time is required.")
    return instant.astimezone(UTC)


def resolve_london_time(
    now: datetime,
    *,
    day: str | date | None = None,
    local_time: str | None = None,
    in_minutes: int | None = None,
) -> tuple[date, str | None]:
    """Resolve structured request arguments to the dated-hours API's London inputs."""
    now_utc = _as_utc(now)
    today = now_utc.astimezone(LONDON).date()
    day = day.strip().lower() if isinstance(day, str) else day
    if in_minutes is not None or day == "now":
        if local_time is not None or (in_minutes is not None and day is not None):
            raise ValueError("Give either a relative time or a date and time.")
        if in_minutes is not None and (type(in_minutes) is not int or in_minutes < 0):
            raise ValueError("Give the number of minutes from now as a non-negative whole number.")
        try:
            resolved = (now_utc + timedelta(minutes=in_minutes or 0)).astimezone(LONDON)
        except OverflowError:
            raise ValueError("The requested time is out of range.") from None
        return resolved.date(), resolved.strftime("%H:%M")

    if day is None or day == "today":
        resolved_day = today
    elif day == "tomorrow":
        resolved_day = today + timedelta(days=1)
    elif isinstance(day, str) and day in _WEEKDAYS:
        resolved_day = today + timedelta(days=(_WEEKDAYS.index(day) - today.weekday()) % 7)
    elif isinstance(day, date) and not isinstance(day, datetime):
        resolved_day = day
    elif isinstance(day, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
        try:
            resolved_day = date.fromisoformat(day)
        except ValueError:
            raise ValueError("Give a valid calendar date.") from None
    else:
        raise ValueError("Give a weekday or a calendar date in YYYY-MM-DD format.")

    if local_time is None:
        return resolved_day, None
    if not WALL_TIME.fullmatch(local_time):
        raise ValueError("Give the UK time in HH:MM format.")
    wall = datetime.combine(resolved_day, time.fromisoformat(local_time))
    # Round-tripping distinguishes a skipped clock time from a repeated one.
    try:
        candidates = {wall.replace(tzinfo=LONDON, fold=fold).astimezone(UTC) for fold in (0, 1)}
        instants = {
            candidate for candidate in candidates
            if candidate.astimezone(LONDON).replace(tzinfo=None) == wall
        }
    except OverflowError:
        raise ValueError("The requested time is out of range.") from None
    if not instants:
        raise ValueError("That UK time does not occur on this date. Give another time.")
    if len(instants) > 1:
        raise ValueError("That UK time occurs twice on this date. Give a time outside the repeated hour.")
    return resolved_day, local_time


def _timestamp(value: object) -> datetime | None:
    if value is None:
        return None
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if isinstance(value, datetime):
            return _as_utc(value)
    except (ValueError, OverflowError):
        pass
    return None


def uk_time(instant: datetime, now: datetime) -> str:
    """The one customer time format: "HH:MM UK time", with the day only when it is not today in London."""
    local, today = instant.astimezone(LONDON), _as_utc(now).astimezone(LONDON).date()
    text = f"{local:%H:%M} UK time"
    days = (local.date() - today).days
    if days == 1:
        return f"{text} tomorrow"
    if days == -1:
        return f"{text} yesterday"
    return text if days == 0 else f"{text} on {local:%a} {local.day} {local:%b}"


def order_timing(row: Mapping, now: datetime) -> OrderTiming:
    """Project only supported timing from an already-scoped status row."""
    now = _as_utc(now)
    raw = row.get("timing")
    raw = raw if isinstance(raw, Mapping) else {}
    state, collection = row.get("state"), row.get("collection")
    facts: OrderTiming = {}

    placed = _timestamp(raw.get("placed_at"))
    if placed is not None and placed > now:
        placed = None

    def actual(key: str) -> datetime | None:
        value = _timestamp(raw.get(key))
        return value if value is not None and value <= now and (placed is None or placed <= value) else None

    authorised = actual("payment_authorised_at")
    captured = actual("payment_captured_at")
    ongoing = state in _ACTIVE_STATES or state == "ready_for_collection"
    if authorised is not None:
        facts["payment_authorised_at"] = uk_time(authorised, now)
        if ongoing:
            facts["elapsed_since_payment_authorisation_minutes"] = floor((now - authorised).total_seconds() / 60)
    if captured is not None and (authorised is None or authorised <= captured):
        facts["payment_captured_at"] = uk_time(captured, now)
        if ongoing:
            facts["elapsed_since_payment_capture_minutes"] = floor((now - captured).total_seconds() / 60)
    if placed is not None:
        facts["placed_at"] = uk_time(placed, now)
        if ongoing:
            facts["elapsed_since_placement_minutes"] = floor((now - placed).total_seconds() / 60)

    completion = None
    if collection is False and state == "delivered":
        completion = actual("delivered_at")
        if completion is not None:
            facts["delivered_at"] = uk_time(completion, now)
    if collection is True:
        if state in {"ready_for_collection", "collected"}:
            ready = actual("ready_at")
            if ready is not None:
                facts["ready_at"] = uk_time(ready, now)
        if state == "collected":
            completion = actual("collected_at")
            if completion is not None:
                facts["collected_at"] = uk_time(completion, now)
                if ready is not None and ready > completion:
                    del facts["ready_at"]
    if placed is not None and completion is not None:
        facts["elapsed_to_completion_minutes"] = floor((completion - placed).total_seconds() / 60)

    if collection is False and state in _ACTIVE_STATES:
        facts["arrival_eta_available"] = False

    if collection is False:
        # SQL supplies min(occurred_at) of food_collected; occurred_at is insert time, so it is only approximate.
        picked = _timestamp(raw.get("rider_picked_up_at"))
        if picked is not None and picked <= now and (placed is None or placed <= picked):
            facts["rider_picked_up_at"] = uk_time(picked, now)
            minutes = floor((now - picked).total_seconds() / 60)
            facts["minutes_since_pickup"] = minutes
            if state == "on_its_way" and minutes >= LONG_SINCE_PICKUP_MINUTES:
                facts["long_since_pickup"] = True

    pickup = _timestamp(raw.get("pickup_at"))
    if (state in PICKUP_ESTIMATE_STATES and isinstance(collection, bool)
            and pickup is not None and (placed is None or pickup >= placed)):
        facts["pickup_at"] = uk_time(pickup, now)
        facts["pickup_estimate_kind"] = "collection" if collection else "restaurant_pickup"
        remaining = (pickup - now).total_seconds()
        if remaining < 0:
            facts["pickup_estimate_status"] = "passed"
        else:
            facts["pickup_estimate_status"] = "upcoming" if remaining else "due_now"
            if collection:
                facts["minutes_until_collection"] = ceil(remaining / 60)
            else:
                facts["minutes_until_restaurant_pickup"] = ceil(remaining / 60)
    return facts
