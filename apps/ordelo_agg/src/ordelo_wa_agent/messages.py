"""Fixed customer copy for the peer conversation."""

ENTRY_UNAVAILABLE = "We can't open the menu right now. Please try again later."
UPDATES_NOTE = "\nOrder updates are available at checkout. Reply STOP to opt out."
WELCOME_UPDATES = "Linked orders get updates here. Reply STOP to opt out."

GREETING_NAMED = "Hi, {name}! Tap Open menu."
GREETING = "Hi! Tap Open menu."

INACTIVITY_CLOSED = "We're ending this chat due to inactivity. Send us a message any time to start again."

MENU = "Choose a town to browse local restaurants."
MENU_TOWN = "Browse restaurants in {town}."
MENU_HINT = "Check the suggested postcode to find restaurants near you."
LOCATION_UNKNOWN_CARD = "Enter your postcode or choose a town to find restaurants near you."
LOCATION_CHOICES = "What's your postcode? You can also share your location or browse towns."
REQUEST_LOCATION = "Share your location to suggest a postcode for the menu."
ORDER_FINDER = "Use Ordelo's order finder to verify and open a previous order."
TOKEN_INVALID = "This one-use link is invalid or expired. Get a new link from Ordelo."
TOKEN_LIMITED = "Too many codes were requested for this number. Please try again later."
# Same copy as the SFCS retained-order refusal (restaurant_agent_runtime.rest_agent.specialist_lifecycle).
ORDER_IN_PROGRESS = ("Of course — we just need to complete your current {mode} order first. "
                     "Once it’s finished, I’ll be happy to help with that.")
