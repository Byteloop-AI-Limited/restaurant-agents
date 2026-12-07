"""The Ordelo menu card: one native WhatsApp URL button ("Open menu") on the bound Ordelo client.

Owner decision (plans/ordelo-wa-conversation/agent-and-threads.md, "WhatsApp card, enquiry and CTA"): every
shopping reply is one Ordelo-branded card whose single button opens the link the handler already built
(town picker, configured town, or picker with an opaque postcode hint). With an Ordelo image configured the card
is an image with a caption; otherwise the same caption and button go in a text message.

One provider attempt per reply. Only a known construction failure before any send (the button cannot be built
for this URL) falls back to the fixed text with the link inline. An error from the provider is never retried
here: the request may already have been accepted.
"""

from typing import Any

from loguru import logger

BUTTON_TITLE = "Open menu"


def _button(url: str) -> Any:
    from pywa.types import ButtonUrl

    return ButtonUrl(title=BUTTON_TITLE, url=url)


async def send_menu_card(wa: Any, *, to: str, url: str, body: str, image: str | None = None) -> None:
    try:
        button = _button(url)
    except Exception as exc:  # construction only: nothing has been sent yet
        logger.warning("ordelo_wa: menu card unavailable error_type={}", type(exc).__name__)
        await wa.send_message(to=to, text=f"{body}\n{url}")
        return
    if image:
        await wa.send_image(to=to, image=image, caption=body, buttons=button)
    else:
        await wa.send_message(to=to, text=body, buttons=button)
