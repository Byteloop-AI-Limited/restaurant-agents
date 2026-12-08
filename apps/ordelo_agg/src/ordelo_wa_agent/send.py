"""Per-turn WhatsApp sender: thread replies and record provider attempts."""

import time


class ThreadedSender:
    def __init__(self, client, state, *, event=False):
        self.client = client
        self.reply_to = state.get("reply_to_msg_id")
        self.pending_stop = (state.get("pending_stop") or {}).get("expires", 0) > time.time()
        self.event = event
        self.attempted = False
        self.returned = False

    async def _send(self, method, **kwargs):
        if self.reply_to:
            kwargs["reply_to_message_id"] = self.reply_to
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

    async def request_location(self, **kwargs):
        return await self._send("request_location", **kwargs)
