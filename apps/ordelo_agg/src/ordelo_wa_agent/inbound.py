"""Validate and deduplicate Meta updates before passing them to the peer graph."""

from collections import OrderedDict


from restaurant_agent_runtime.rest_agent.agent_wa_senders import CallbackButtonData

from ordelo_wa_agent.consent import ConsentData
from ordelo_wa_agent.progress import PHONE


class InboundHandler:
    def __init__(self, settings, wa_client, runner):
        self._wa, self._settings, self._runner = wa_client, settings, runner
        self._seen: OrderedDict[str, None] = OrderedDict()

    def _validate(self, client, event):
        if client is not self._wa:
            return None
        inbox = getattr(getattr(event, "metadata", None), "phone_number_id", None)
        if inbox is not None and str(inbox) != self._settings.inbox:
            return None
        user = getattr(event, "from_user", None)
        sender = str(getattr(user, "wa_id", "") or "")
        message_id = getattr(event, "id", None)
        if not PHONE.fullmatch(sender) or not isinstance(message_id, str) or not message_id or message_id in self._seen:
            return None
        self._seen[message_id] = None
        if len(self._seen) > 5000:
            self._seen.popitem(last=False)
        return sender, message_id, getattr(user, "name", None)

    async def __call__(self, client, message):
        identity = self._validate(client, message)
        if identity:
            await self._runner.customer_turn(
                *identity, text=getattr(message, "text", None) or "", pin=getattr(message, "location", None),
            )

    async def callback(self, client, event):
        identity = self._validate(client, event)
        if not identity:
            return
        raw = getattr(event, "data", "")
        if not isinstance(raw, str) or len(raw) > 256:
            return
        consent = ConsentData.parse(raw)
        try:
            if consent:
                data = CallbackButtonData(action="/OrdeloSelectConsent", token=consent.t)
            else:
                data = CallbackButtonData.model_validate_json(raw)
        except ValueError:
            return
        if data.action == "/OrdeloOption" and set(data.model_extra or {}) == {"label"}:
            label = data.label
            if isinstance(label, str) and 1 <= len(label) <= 24:
                await self._runner.customer_turn(*identity, text=label)
        elif (data.action in {"/OrdeloStop", "/OrdeloSelectConsent"}
              and set(data.model_extra or {}) == {"token"}
              and isinstance(data.token, str) and 24 <= len(data.token) <= 64):
            context = getattr(getattr(event, "reply_to_message", None), "message_id", None)
            await self._runner.customer_turn(*identity, callback=data, callback_context=context)
