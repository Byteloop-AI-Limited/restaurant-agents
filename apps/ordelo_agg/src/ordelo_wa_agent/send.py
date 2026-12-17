"""Per-turn WhatsApp sender that quotes order receipts and records provider attempts.
  Functions/Classes
    . quote_for, ThreadedSender (required=(value, line): append line to a text send that lacks value)
  Key Functions:
    . ThreadedSender.send_location - sends a quoted WhatsApp location pin through the turn client
"""

import re
import time

_UNSET = object()


def quote_for(state, order_number):
    """The receipt message id to quote for a reply about order_number: only the receipt stored for that same order."""
    reply_to = state.get("reply_to_msg_id")
    return reply_to if reply_to and order_number and state.get("order_number") == order_number else None


_STOP_INSTRUCTION = re.compile(
    r"\b(?:reply|respond|text|send|type|message|say)\b(?:\s+(?:with|me|us|back|the\s+(?:word|keyword)))*"
    r"\s*[\"'“‘*_]*STOP\b", re.I)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")


def drop_stop_instructions(text: str) -> str:
    """Remove any sentence telling the customer to reply STOP, so old conversation history cannot reintroduce the
    retired keyword. Text without such a sentence is returned unchanged; a line left empty is removed."""
    if not isinstance(text, str) or not _STOP_INSTRUCTION.search(text):
        return text
    lines = []
    for line in text.split("\n"):
        if _STOP_INSTRUCTION.search(line):
            line = " ".join(part for part in _SENTENCE_BREAK.split(line) if not _STOP_INSTRUCTION.search(part))
            if not line.strip():
                continue
        lines.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


class ThreadedSender:
    """The quote is chosen for each send: pass reply_to_message_id=quote_for(state, order) to a send. Nothing is
    quoted by default unless default_quote is given (a customer turn passes the receipt of its single tracked order,
    so ordinary replies about that order still quote its own receipt and never another order's). An order-event sender serves one order and its shared update_customer tool passes the stored
    receipt id for whatever order it holds, so that sender is created with the quote for its own order (possibly
    None) and overrides the tool's value."""

    def __init__(self, client, state, *, event=False, quote=_UNSET, default_quote=None,
                 order_number=None, code_message=False, required=None):
        self.client = client
        # (value, line): a text send that lacks value gets line appended, so a model-written delivery-code update
        # always carries the code.
        self.required = required
        self.order_number = order_number
        self.code_message = code_message
        self.last_update_text = dict(state.get("last_update_text") or {})
        self.update_changed = False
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
        # The single outbound text boundary of a turn: STOP is no longer offered, whatever the model or history says.
        for key in ("text", "caption"):
            if isinstance(kwargs.get(key), str):
                kwargs[key] = drop_stop_instructions(kwargs[key])
        if "text" in kwargs and not kwargs["text"] and method == "send_message":
            return None  # nothing but the retired instruction was left to send
        if (self.required and method == "send_message" and isinstance(kwargs.get("text"), str)
                and self.required[0] not in kwargs["text"]):
            kwargs["text"] = f"{kwargs['text'].rstrip()}\n\n{self.required[1]}"
        text = kwargs.get("text") if method == "send_message" else None
        if (self.event and self.order_number and isinstance(text, str) and not self.code_message
                and self.last_update_text.get(self.order_number) == text):
            self.attempted = self.returned = True  # accepted without another provider call
            return None
        self.attempted = True
        result = await getattr(self.client, method)(**kwargs)
        self.returned = True
        if self.event and self.order_number and isinstance(text, str):
            if self.code_message:
                self.last_update_text.pop(self.order_number, None)
            else:
                self.last_update_text[self.order_number] = text
            self.update_changed = True
        return result

    async def send_message(self, **kwargs):
        return await self._send("send_message", **kwargs)

    async def send_image(self, **kwargs):
        return await self._send("send_image", **kwargs)

    async def send_location(self, **kwargs):
        return await self._send("send_location", **kwargs)

    async def request_location(self, **kwargs):
        return await self._send("request_location", **kwargs)
