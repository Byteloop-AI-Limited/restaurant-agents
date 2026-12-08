"""Strict marketing-consent button wire format."""

import json

import pytest

from ordelo_wa_agent.consent import ACTION, ConsentData, card_buttons


TOKEN = "A" * 43


def payload(**over):
    base = {"a": ACTION, "v": 1, "r": "yes", "t": TOKEN}
    base.update(over)
    return json.dumps(base, separators=(",", ":"))


# --- payload and card ---------------------------------------------------------------------------------------------

def test_payload_round_trip_and_size():
    yes, no = card_buttons(TOKEN, "B" * 43)
    assert (yes.title, no.title) == ("Yes", "No")
    assert len(yes.callback_data) <= 256
    assert ConsentData.parse(yes.callback_data) == ConsentData(a=ACTION, v=1, r="yes", t=TOKEN)
    assert ConsentData.parse(no.callback_data).r == "no"


@pytest.mark.parametrize("raw", [
    payload(a="/SelectConsent"), payload(v=2), payload(r="YES"), payload(r="maybe"), payload(t="short"),
    payload(t="A" * 42 + "!"), payload(extra="x"), json.dumps({"a": ACTION, "v": "1", "r": "yes", "t": TOKEN}),
    "not json", None, "x" * 300,
])
def test_strict_payload_rejects(raw):
    assert ConsentData.parse(raw) is None
