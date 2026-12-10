# Ordelo WhatsApp pre-launch guard

Implemented locally on 10 December 2026 in the `ORDELO_WA` peer. See
[ADR-0032](../docs/adr/0032-ordelo-wa-prelaunch-guard.md) and the
[deployment runbook](../apps/ordelo_agg/DEPLOYMENT.md#whatsapp-public-hold).

## Customer experience

Overwatch numbers can use the assistant during pre-launch. Other senders get
one welcome every ten minutes per app process. It is sent without opening a
conversation thread or calling the model.

> Hi Priya, and welcome to Ordelo!
>
> I'm Ordelo's AI ordering assistant. From *16 December*, when Ordelo launches, I'll be right here to help you order from your favourite local restaurants.
>
> Until then, please have a look around. Tap *Open menu* to browse restaurants in Orpington and see how much you could save by ordering direct.
>
> We can't wait to welcome you on launch day.

The greeting uses the sender's WhatsApp display name and falls back to “Hi there”.
**Open menu** links to the configured storefront at `/town/orpington?via=wa`.
A missing or invalid storefront base produces a text-only welcome.

## Dispatch design

PyWA checks handlers in descending priority and stops at the first match
because the app client uses `continue_handling=False`. With `ORDELO_WA_HOLD=on`, the peer registers
priority-10 handlers for plain messages, callback buttons and list selections.
An async PyWA filter checks the existing Overwatch list. A failed lookup
keeps the guard in effect for all senders. Overwatch updates fall through to
the ordinary handlers.

The welcome callback runs the existing inbox, sender and message-ID checks.
A bounded, per-process cooldown suppresses bursts. The existing card sender
uses an optional configured image and makes one provider attempt. Logs omit
sender IDs, URLs and message IDs.

The guard covers public STOP messages and Check status taps. The pre-launch
release assumes public WhatsApp ordering and order updates are closed.
Outbound wakes and status messages have their own handlers.

## Codemap

| File | Change |
| --- | --- |
| [app.py](../apps/ordelo_agg/src/ordelo_wa_agent/app.py) | Register the three priority handlers and compose the guard with the bound WhatsApp client. |
| [hold.py](../apps/ordelo_agg/src/ordelo_wa_agent/hold.py) | Match public senders in the PyWA filter, apply the cooldown and send the Orpington welcome. |
| [inbound.py](../apps/ordelo_agg/src/ordelo_wa_agent/inbound.py) | Route matched updates through the existing validation and deduplication. |
| [settings.py](../apps/ordelo_agg/src/ordelo_wa_agent/settings.py) and [fly.toml](../apps/ordelo_agg/fly.toml) | Read the process environment at startup and enable the hold in the pre-launch manifest. |
| [messages.py](../apps/ordelo_agg/src/ordelo_wa_agent/messages.py) | Store the welcome and text-only fallback copy. |
| [storefront.py](../apps/ordelo_agg/src/ordelo_wa_agent/storefront.py) and [menu_card.py](../apps/ordelo_agg/src/ordelo_wa_agent/menu_card.py) | Reuse the existing allowlist lookup, town link and URL card. |
| [test_hold.py](../apps/ordelo_agg/tests/test_hold.py) and [test_menu_navigation.py](../apps/ordelo_agg/tests/test_menu_navigation.py) | Check dispatch, allowlist failure, cooldown, deduplication, and the serialized CTA through the offline Meta webhook. |

## Rollout

1. Deploy the pre-launch peer release with the guard registered.
2. In an authorized canary, send a greeting from a public number, open the
   Orpington menu, and confirm that an Overwatch number reaches the assistant.
3. On 16 December, set `ORDELO_WA_HOLD="off"` in the peer's Fly manifest and
   apply the deployment. Send a greeting from a public number and confirm
   it reaches the assistant.
4. Retain the hold for reuse. Review the card copy and URL before enabling
   it for another event.
