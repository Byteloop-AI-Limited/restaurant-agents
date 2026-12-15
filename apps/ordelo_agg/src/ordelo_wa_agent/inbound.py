"""Validate and deduplicate Meta updates before a hold reply or a peer graph turn."""

import re
from collections import OrderedDict

from restaurant_agent_runtime.rest_agent.agent_wa_senders import CallbackButtonData

from ordelo_wa_agent.consent import ConsentData
from ordelo_wa_agent.menu_navigation import MenuCallback
from ordelo_wa_agent.operator_commands import command
from ordelo_wa_agent.progress import PHONE

ORDER_NUMBER = re.compile(r"[A-Z0-9]{4}-[A-Z0-9]{4}-[0-9]{2}")


class InboundHandler:
    def __init__(self, settings, wa_client, runner, hold=None, hold_interactions=None):
        self._wa, self._settings, self._runner = wa_client, settings, runner
        self.hold = hold
        self._hold_interactions = hold_interactions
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

    async def held_message(self, client, event):
        await self._held(client, event, record=True)

    async def held(self, client, event):
        await self._held(client, event, record=False)

    async def _held(self, client, event, *, record):
        identity = self._validate(client, event)
        if identity and self.hold is not None:
            sender, _, wa_name = identity
            if record and self._hold_interactions is not None:
                await self._hold_interactions.record(sender, wa_name)
            await self.hold.send(sender, wa_name)

    async def __call__(self, client, message):
        identity = self._validate(client, message)
        if not identity:
            return
        name = command(getattr(message, "text", None)) if getattr(message, "location", None) is None else None
        if name:
            await self._runner.operator_command(identity[0], name)
        else:
            await self._runner.customer_turn(
                *identity, text=getattr(message, "text", None) or "", pin=getattr(message, "location", None),
                callback_context=getattr(getattr(message, "reply_to_message", None), "message_id", None),
            )

    async def callback(self, client, event):
        identity = self._validate(client, event)
        if not identity:
            return
        raw = getattr(event, "data", "")
        if not isinstance(raw, str) or len(raw) > 256:
            return
        context = getattr(getattr(event, "reply_to_message", None), "message_id", None)
        try:
            menu = MenuCallback.model_validate_json(raw)
        except ValueError:
            pass
        else:
            await self._runner.customer_turn(*identity, menu_callback=menu, callback_context=context)
            return
        consent = ConsentData.parse(raw)
        try:
            if consent:
                data = CallbackButtonData(action="/OrdeloSelectConsent", token=consent.t)
            else:
                data = CallbackButtonData.model_validate_json(raw)
        except ValueError:
            return
        if data.action == "/OrdeloCheckStatus" and set(data.model_extra or {}) == {"order_number"}:
            if isinstance(data.order_number, str) and ORDER_NUMBER.fullmatch(data.order_number):
                await self._runner.customer_turn(*identity, check_status=True, check_order=data.order_number)
        elif data.action == "/OrdeloOption" and set(data.model_extra or {}) == {"label"}:
            if data.label == "Check status":
                await self._runner.customer_turn(*identity, check_status=True)
            elif data.label in ("STOP", "Stop updates"):
                # Compat: remove after <24h + rollback window> (retire-stop-plan.md step 2.3). Retry buttons are no
                # longer issued; a replayed one is treated as the customer's text (STOP -> clarify, Stop updates -> stop).
                await self._runner.customer_turn(*identity, text=data.label)
        elif (data.action in {"/OrdeloStop", "/OrdeloSelectConsent"}
              and set(data.model_extra or {}) == {"token"}
              and isinstance(data.token, str) and 24 <= len(data.token) <= 64):
            await self._runner.customer_turn(*identity, callback=data, callback_context=context)
