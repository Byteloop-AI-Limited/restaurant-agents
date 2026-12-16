"""Grounded public privacy information; never derive a destination from customer or model text."""

import re
from urllib.parse import urlsplit

from ordelo_wa_agent.storefront import _validate

POLICIES = {
    "cookies": ("/cookies", "Ordelo uses cookies and similar storage for your basket, checkout and secure order status. See Cookie details for information about controls."),
    "saved": ("/privacy#saved-delivery-details", "You can choose to remember a delivery address for a future eligible checkout, and replace or forget it there. Forgetting it removes future checkout suggestions, not past order records. Keep your shopping link private."),
    "offers": ("/privacy#offers-and-marketing", "You may see public offers while browsing or ordering. Ordelo WhatsApp marketing has a separate choice. Reply STOP to request stopping marketing and order updates; confirmation is required."),
    "ai": ("/privacy#ai-and-whatsapp", "I’m Ordelo’s AI assistant. A large language model helps answer questions using your messages, recent conversation and relevant context, which can include order information."),
    "privacy": ("/privacy", "For access, correction or deletion of personal data, contact privacy@byteloop.ai."),
}
CONTACT = "For questions about retention, training, sharing or settings, contact privacy@byteloop.ai."
# The production storefront and the explicitly supported local test tunnel, not arbitrary config hosts.
POLICY_ORIGINS = frozenset({"https://restaurant.ordelo.app", "https://restaurant-test.ordelo.app"})


def topics(text: str) -> list[str]:
    """Recognise explicit policy questions only. This is a food-ordering chat: anything ambiguous (cookies as a
    product, a saved address used for delivery, a discount, a train) must fall through to the model."""
    t = text.casefold()
    question = informational(text)
    found = []
    if re.search(
        r"\b(?:browser storage|local storage|session storage|cookie (?:policy|notice|settings|banner|details|consent))\b"
        r"|\b(?:what|which)\s+cookies\b|\bcookies?\b.{0,30}\b(?:do you use|you use|track\w*|tracking|privacy|website|site|browser|storage|consent)\b"
        r"|\b(?:use|uses|using|set|store|stores)\s+cookies\b.{0,40}\b(?:track\w*|privacy|website|site|browser|me|us)\b"
        r"|\b(?:do|does)\s+(?:you|ordelo|this (?:site|website))\s+use\s+cookies\b"
        r"|\b(?:privacy|tracking|website|browser|site)\b.{0,30}\bcookies?\b", t):
        found.append("cookies")
    if question and re.search(
        r"\b(?:forget|delete|remove|erase|clear|stop remembering)\b.{0,30}\b(?:saved|remembered|stored)?\s*(?:address|delivery details)\b"
        r"|\b(?:do you|does ordelo|will you|why do you)\s+(?:save|store|keep|remember)\b.{0,30}\b(?:address|delivery details)\b"
        r"|\b(?:saved|remembered|stored)\s+(?:delivery )?(?:address|details)\b.{0,40}\b(?:privacy|safe|secure|private|delete|forget|how long|who)\b", t):
        found.append("saved")
    marketing = re.search(r"\bmarketing\b|\bopt[ -]?out\b|\bunsubscribe\b|\bpromotional (?:messages?|texts?)\b", t)
    offers_choice = re.search(r"\b(?:offers?|promotions?)\b", t) and re.search(
        r"\b(?:receiv\w*|getting|sending|sent|consent|opt\w*|unsubscribe|privacy|my data|personal\w*)\b", t)
    updates_question = question and re.search(
        r"\b(?:stop|disable|turn off)\b.{0,40}\b(?:messages|updates|notifications)\b", t)
    if marketing or offers_choice or updates_question:
        found.append("offers")
    if re.search(
        r"\bis\s+(?:this|that|it)\s+(?:an?\s+)?(?:ai|a\.i\.|bot|robot|chatbot|automated|human|real person)\b"
        r"|\bare\s+you\s+(?:an?\s+)?(?:ai|bot|robot|chatbot|human|real person|automated|llm)\b"
        r"|\b(?:talking|speaking|chatting|messaging)\s+(?:to|with)\s+(?:an?\s+)?(?:ai|bot|robot|chatbot|human|real person|machine)\b"
        r"|\b(?:language model|llm|artificial intelligence|chatgpt)\b|\btrain(?:ed|ing)?\s+(?:on|with)\b", t):
        found.append("ai")
    general_data = re.search(r"\b(?:privacy|personal (?:data|information)|my data|data protection|data sharing|retention)\b", t)
    data_practice = question and re.search(
        r"\b(?:store|keep|retain|share|delete|erase|copy of|access to)\b.{0,30}\b(?:chat|chats|messages|personal|data|information|order status)\b", t)
    if general_data or data_practice:
        found.append("privacy")
    return found


def asks_status(text: str) -> bool:
    return bool(re.search(
        r"\b(?:where(?:'s| is) (?:my|the) order|how(?:'s| is) (?:my|the) order|"
        r"(?:check|show|tell me|what(?:'s| is))\b.{0,25}\b(?:status|progress)\b.{0,20}\b(?:my|the) order|"
        r"(?:^|\band\s+)(?:please\s+)?(?:check|track)\s+my\s+(?:current\s+)?order|"
        r"what(?:'s| is)\s+(?:my|the)\s+order(?:'s)?\s+(?:status|progress))\b", text, re.I))


def without_urls(text: str) -> str:
    """Mixed status answers may contain model text, but only app-selected links reach the customer."""
    return re.sub(r"(?i)\b(?:https?://|www\.)\S+", "[link omitted]", text)


def informational(text: str) -> bool:
    if re.match(r"\s*(?:(?:can|could|would) you|please)\s+(?:please\s+)?(?:stop|cancel|disable|turn off|unsubscribe)\b", text, re.I):
        return False
    return bool("?" in text or re.match(r"\s*(?:how|what|why|where|when|can|could|do|does|is|are|will|would|tell me|explain)\b", text, re.I))


async def answer(storefront, selected: list[str]) -> str:
    try:
        base = _validate(await storefront.base())
        if urlsplit(base).path not in ("", "/") or base not in POLICY_ORIGINS:
            raise ValueError("Policy host is not an approved origin")
    except Exception:
        base = None
    parts = []
    for topic in selected:
        path, explanation = POLICIES[topic]
        parts.append(f"{explanation} {base}{path}" if base else explanation)
    parts.append(CONTACT)
    return "\n\n".join(parts)
