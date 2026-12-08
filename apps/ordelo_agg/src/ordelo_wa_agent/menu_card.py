"""Ordelo URL cards: one native WhatsApp URL button on the bound Ordelo client.

send_url_card is the shared sender; send_menu_card ("Open menu") and progress.Progress's private order-page link
("Open order page") use it.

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


def _button(url: str, title: str = BUTTON_TITLE) -> Any:
    from pywa.types import ButtonUrl

    return ButtonUrl(title=title, url=url)


async def send_url_card(wa: Any, *, to: str, url: str, body: str, title: str, image: str | None = None) -> Any:
    """One provider attempt. Only a construction failure (before any send) falls back to the body with the URL inline.
    The URL is never logged: for the order-page card it is a bearer link."""
    try:
        button = _button(url, title)
    except Exception as exc:  # construction only: nothing has been sent yet
        logger.warning("ordelo_wa: url card unavailable title={} error_type={}", title, type(exc).__name__)
        return await wa.send_message(to=to, text=f"{body}\n{url}")
    if image:
        return await wa.send_image(to=to, image=image, caption=body, buttons=button)
    else:
        return await wa.send_message(to=to, text=body, buttons=button)


async def send_menu_card(wa: Any, *, to: str, url: str, body: str, image: str | None = None) -> None:
    await send_url_card(wa, to=to, url=url, body=body, title=BUTTON_TITLE, image=image)
