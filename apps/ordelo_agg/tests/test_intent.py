"""Deterministic intent classification: STOP and invitations come before shopping."""

import pytest

from ordelo_wa_agent.intent import classify

TOWNS = ("salisbury", "orpington")


@pytest.mark.parametrize("text", ["STOP", "stop", " Stop. ", "unsubscribe", "stop updates"])
def test_stop(text):
    assert classify(text, TOWNS).kind == "stop"


def test_invitation_wins_over_shopping_words():
    assert classify("I want updates for my order ORDELO-INV-abcdefghijklmnop1234", TOWNS).kind == "invitation"


@pytest.mark.parametrize("text,town,postcode", [
    ("order", None, None), ("Hi", None, None), ("menu please", None, None),
    ("food in Salisbury", "salisbury", None), ("deliver to sp1 1aa", None, "SP1 1AA"),
    ("BR6 0AA", None, "BR6 0AA"), ("orpington", "orpington", None),
])
def test_shopping_with_optional_hints(text, town, postcode):
    intent = classify(text, TOWNS)
    assert (intent.kind, intent.town_hint, intent.postcode_hint) == ("shopping", town, postcode)


@pytest.mark.parametrize("text", ["", None, "thanks", "what time is it", "stop it now please"])
def test_other(text):
    assert classify(text, TOWNS).kind == "other"
