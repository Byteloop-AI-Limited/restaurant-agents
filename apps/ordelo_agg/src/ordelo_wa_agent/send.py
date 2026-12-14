"""Per-turn WhatsApp sender that quotes order receipts and records provider attempts.
  Functions/Classes
    . quote_for, ThreadedSender
  Key Functions:
    . ThreadedSender.send_location - sends a quoted WhatsApp location pin through the turn client
"""

import time

_UNSET = object()


def quote_for(state, order_number):
    """The receipt message id to quote for a reply about order_number: only the receipt stored for that same order."""
    reply_to = state.get("reply_to_msg_id")
    return reply_to if reply_to and order_number and state.get("order_number") == order_number else None


class ThreadedSender:
    """The quote is chosen for each send: pass reply_to_message_id=quote_for(state, order) to a send. Nothing is
    quoted by default unless default_quote is given (a customer turn passes the receipt of its single tracked order,
    so ordinary replies about that order still quote its own receipt and never another order's). An order-event sender serves one order and its shared update_customer tool passes the stored
    receipt id for whatever order it holds, so that sender is created with the quote for its own order (possibly
    None) and overrides the tool's value."""

    def __init__(self, client, state, *, event=False, quote=_UNSET, default_quote=None):
        self.client = client
        self.fixed_quote = quote
        self.default_quote = default_quote
        self.pending_stop = (state.get("pending_stop") or {}).get("expires", 0) > time.time()
        self.event = event
        self.attempted = False
        self.returned = False

    async def _send(self, method, **kwargs):
        if self.fixed_quote is not _UNSET:
            kwargs.pop("reply_to_message_id", None)
            if self.fixed_quote:
                kwargs["reply_to_message_id"] = self.fixed_quote
        elif "reply_to_message_id" in kwargs:
            if not kwargs["reply_to_message_id"]:
                kwargs.pop("reply_to_message_id")
        elif self.default_quote:
            kwargs["reply_to_message_id"] = self.default_quote
        if self.event and self.pending_stop and "text" in kwargs:
            kwargs["text"] += "\nUse the Yes or No buttons on the stop request to choose whether updates continue."
        self.attempted = True
        result = await getattr(self.client, method)(**kwargs)
        self.returned = True
        return result

    async def send_message(self, **kwargs):
        return await self._send("send_message", **kwargs)

    async def send_image(self, **kwargs):
        return await self._send("send_image", **kwargs)

    async def send_location(self, **kwargs):
        return await self._send("send_location", **kwargs)

    async def request_location(self, **kwargs):
        return await self._send("request_location", **kwargs)
