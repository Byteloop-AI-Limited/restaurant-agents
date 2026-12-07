"""Fixed customer texts. No model writes these.

The welcome (graph.send_welcome_message) is GREETING_NAMED or GREETING, then the link's menu line (MENU, MENU_TOWN,
MENU_HINT or LOCATION_UNKNOWN_CARD), then any answer to the first message, then UPDATES_NOTE when the link carries an
entry token. The link itself is only ever in the card's single "Open menu" button, never in a body.
"""

ENTRY_UNAVAILABLE = "Sorry, we can't start an order from WhatsApp right now. Please try again a little later."
UPDATES_NOTE = "\nOrder with this link and we'll send your order updates to this chat. Reply STOP to turn them off."

# Welcome greeting: once per new conversation, with the WhatsApp display name when it is usable.
GREETING_NAMED = "Hi, {name}! Welcome to Ordelo."
GREETING = "Hi! Welcome to Ordelo."

# Menu card lines (what the "Open menu" button does for this link).
MENU = "Tap Open menu to browse local restaurants and place an order."
MENU_TOWN = "Tap Open menu to see restaurants in {town} and order."
MENU_HINT = "We've filled in {postcode}: tap Open menu, check it and press Go."
LOCATION_UNKNOWN_CARD = "We couldn't find a postcode for that location. Choose your town and enter your postcode there."
