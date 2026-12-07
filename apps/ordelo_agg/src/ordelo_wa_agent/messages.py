"""Fixed customer texts. No model writes these."""

SHOPPING_LINK = "Here's your Ordelo link to order from local restaurants:\n{url}"
ENTRY_UNAVAILABLE = "Sorry, we can't start an order from WhatsApp right now. Please try again a little later."
HELP = "Hi! Reply ORDER and we'll send you a link to order from local restaurants on Ordelo."
STOPPED = "Done. You won't get order updates from this chat."
INVITATION_NOT_READY = "Order update invitations aren't available yet."
SHOPPING_LINK_HINT = "Here's your Ordelo link to order from local restaurants:\n{url}\nWe've filled in {postcode}: check it and press Go."
LOCATION_UNKNOWN = "We couldn't find a postcode for that location. Here's your Ordelo link; enter your postcode there:\n{url}"
UPDATES_NOTE = "\nOrder with this link and we'll send your order updates to this chat. Reply STOP to turn them off."

# Menu card bodies (the link goes in the card's single "Open menu" button, never in the body).
WELCOME = "Welcome to Ordelo. Choose your town to see restaurants and order."
WELCOME_TOWN = "Welcome to Ordelo. Tap Open menu to see restaurants in {town} and order."
WELCOME_HINT = "Welcome to Ordelo. We've filled in {postcode}: check it and press Go."
LOCATION_UNKNOWN_CARD = "We couldn't find a postcode for that location. Choose your town and enter your postcode there."
