"""Customer copy and safe display names for the Ordelo WhatsApp peer."""

import re
import unicodedata

ENTRY_UNAVAILABLE = "We can't open the menu right now. Please try again later."
GREETING_NAMED = "Hi, {name}!"
GREETING = "Hi there!"
WELCOME_INTRO = (
    "I’m Ordelo’s AI assistant, and I’m here to help with your delivery or collection order. "
    "Ask me what’s on the menu or which restaurants are open."
)
WELCOME_UPDATES = "I can keep you posted here on orders you start from my menu link."
WELCOME_ACTIVE_ORDER = "You can ask me how your order is getting on."
WELCOME_MENU = "Ready to have a look? Tap Open menu below."

INACTIVITY_CLOSED = "We're ending this chat due to inactivity. Send us a message any time to start again."

MENU = "Choose a town to browse local restaurants."
MENU_TOWN = "Browse restaurants in {town}."
MENU_HINT = "Check the suggested postcode to find restaurants near you."
LOCATION_UNKNOWN_CARD = "Enter your postcode or choose a town to find restaurants near you."
LOCATION_CHOICES = "What's your postcode? You can also share your location or browse towns."
REQUEST_LOCATION = "Share a pin to find your nearest Ordelo town."
MENU_FAILURES = {
    "outside_coverage": "We don’t have an Ordelo town within 10 miles of there. You can still browse all towns.",
    "unknown_postcode": "I couldn’t find that postcode. Try another postcode or browse towns.",
    "unavailable": "I couldn’t check nearby towns just now. Try again or browse towns.",
}
ORDER_FINDER = "Use Ordelo's order finder to verify and open a previous order."
TOKEN_INVALID = "This one-use link is invalid or expired. Get a new link from Ordelo."
TOKEN_LIMITED = "Too many codes were requested for this number. Please try again later."
# Same copy as the SFCS retained-order refusal (restaurant_agent_runtime.rest_agent.specialist_lifecycle).
ORDER_IN_PROGRESS = ("Of course — we just need to complete your current {mode} order first. "
                     "Once it’s finished, I’ll be happy to help with that.")

_NAME_BLOCKED = re.compile(r"\d{3,}|https?:|www\.|@|[<>{}\[\]*_~`|\\]", re.I)  # phone-like digit runs only


def display_name(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    name = " ".join("".join(ch for ch in raw if unicodedata.category(ch)[0] != "C").split())
    if not name or len(name) > 40 or _NAME_BLOCKED.search(name) or not any(ch.isalpha() for ch in name):
        return None
    return name


# Update this copy before using the public hold for a different event.
_HOLD_INTRO = (
    "Hi {name}, and welcome to Ordelo!\n\n"
    "I'm Ordelo's AI ordering assistant. From *16 December*, when Ordelo launches, "
    "I'll be right here to help you order from your favourite local restaurants."
)
_HOLD_SIGNOFF = "We can't wait to welcome you on launch day."
HOLD_WELCOME = (
    f"{_HOLD_INTRO}\n\n"
    "Until then, please have a look around. Tap *Open menu* to browse restaurants in Orpington "
    "and see how much you could save by ordering direct.\n\n"
    f"{_HOLD_SIGNOFF}"
)
HOLD_NO_LINK = f"{_HOLD_INTRO}\n\n{_HOLD_SIGNOFF}"
