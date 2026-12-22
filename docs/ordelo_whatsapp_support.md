# Ordelo WhatsApp order support

The Ordelo WhatsApp peer (`ORDELO_WA`) handles support on its own chat thread.
OrdeloAgent owns support cases and rider instruction updates. The peer calls
scoped database RPCs; it does not contact support staff or riders directly.
See [deployment prerequisites](../apps/ordelo_agg/DEPLOYMENT.md#whatsapp-support-release).

## Conversation and order facts

- While an order is open, the prompt allows browsing restaurants, dishes,
  prices and hours in chat. It tells the assistant not to ask for a postcode,
  offer a menu link or a separate order, or change, switch or transfer the
  open order. This is separate from the [shopping-link checkout check](adr/0030-ordelo-one-order-in-progress-per-chat.md).
- For food changes or cancellation advice, give the order reference and the
  restaurant phone if available. Otherwise direct the customer to **Track
  order** on the receipt, then its help section. Use a valid phone from
  unlocked details first, then `restaurant_master.public_phone`. Never guess
  a number or give out a rider's number.
- The first model step of an ordinary customer turn with an open order tries
  a fresh `ordelo_wa_status` read. It does not change the selected order and
  omits the facts if the read fails. The prompt also asks the model to call
  `order_status` for timing and progress follow-ups rather than trust old chat
  text. For a collection order, use its latest collection wording without
  mentioning a rider or assuming the food is ready.
- A scheduled pickup is not an arrival estimate or proof of pickup. For a
  delivery on its way, the pickup event supplies an approximate UK pickup
  time if known. At 30 minutes or more since that pickup, acknowledge the wait
  and give the elapsed time and restaurant contact or the Track order help
  route. Escalate as a late delivery if the customer asks for help.
- When asked about payment, use the returned wording. Authorised means a card
  hold, not a captured payment. If the order is already on its way, delivered
  or collected and payment is still authorised, say the final charge is being
  processed. Rider assignment does not prove capture.
- Keep replies short and warm, using British English by default and following
  the customer's language choice. Keep references, amounts and times exact.

## Progress and delivery code (17 December 2026)

Final linked-order progress stays final; a cancelled order's payment outcome
can still advance. The peer rechecks a blocking order at the shopping-link gate
and releases stopped, expired or final bindings. Ordinary event updates are
plain text; a payment receipt has Track order only while its order is open.
Identical consecutive event texts for an order are suppressed after a successful
provider send.

For a chat-started order, delivery-code sharing requires that order's explicit
buyer opt-in. Invitation-linked orders still require live page proof. The peer
claims against the expected dispatch and sends eligible assignment or first
pickup progress together with the code. Both that update and a late invitation
release are agent event runs: the agent sees the code, sends it with
`update_customer` (the code line is appended if its text drops the code; fixed
wording if the model fails), keeps it in the chat history and can repeat it when
the customer asks (owner, 17 Dec 2026, ADR-0029). A late release defers while an assignment ticket is pending and retries for about a minute
(`HANDOVER_RETRY_DELAYS`) until that ticket finishes. Ambiguous
provider sends are not retried. See ADR-0027 and ADR-0029.

## Support actions

`escalate_to_overwatch` calls `ordelo_wa_support_raise`. An explicit order
cancellation or request for a person goes to support without a confirmation
question. Asking whether cancellation is possible is advice only; withdrawing
messages is a separate flow (ADR-0035: no STOP keyword is advertised). Other reasons include a delivery marked delivered but
reported missing, a late delivery when help is requested, wrong or missing
items, food quality, an actual address change, a refund demand after declining
to call the restaurant, uncertain payment evidence, or an unreachable restaurant.
The prompt asks for one escalation per message and an optional short summary
without phone numbers, addresses or codes.

`raised` or `reminded` means the request was passed to support, not that a
person has joined or will respond by a particular time. `recent` means support
already has the case; use the UK time if returned. On failure, offer the
restaurant phone or Track order help rather than retrying; for `no_access`, use
the order finder. Escalation does not cancel, refund or change the order.

`update_delivery_instructions` calls `rider_instruction_save` for a linked
delivery. It replaces the previous instruction, so the prompt tells the
assistant to combine an addition with instructions already saved in the chat
unless the customer asks to replace them. A different address is an escalation,
not a delivery instruction.

- `saved`: confirm the update, or say the rider will see it when assigned if
  there is no rider yet. Do not say it has been delivered or seen.
- `too_late`: say the note can no longer be changed here and give the
  restaurant contact if available. This happens only once the order is
  delivered or finished: an order on its way after pickup can still be
  updated (owner decision, 14 Dec 2026). `unclear`: offer to pass it to support
  and wait for agreement before escalating.
- `not_delivery`: use the order's own collection status when returned and
  offer the restaurant phone if available. Do not invent a status.
- `no_access`: use the order finder. On `invalid` or an error, say it could
  not be saved, offer the restaurant contact if available and do not retry.

`share_rider_location` (14 Dec 2026) calls `ordelo_wa_rider_location_request`
for every question about where the rider or the food is now, on a delivery
order after pickup. The model must not answer from earlier replies. Before
pickup it answers from the order facts without calling the tool, and if
`long_since_pickup` is true it escalates `late_delivery` instead. OrdeloAgent
decides in SQL (`wa_location_demand`), with the same 5-minute reuse and
cooldown as the restaurant agents plus a cap of 2 rider prompts per dispatch
for the chat.

- `pin_sent`: the WhatsApp location pin (quoting the order's receipt) is
  already in the chat. Kind `rider` is labelled "Rider's location at HH:MM",
  kind `pickup` "Collected from the restaurant at HH:MM". Never say the rider
  was asked, and never say "tracking" or "live".
- `prompt`: the only result that may be reported as "I've asked your rider".
  `waiting`: already asked; the pin will be sent here when they share it.
- `limit_reached`: the rider was asked twice. The last pin is re-shared when
  one exists, and the assistant offers support (escalate on yes).
- `not_picked_up`: answer from the order facts. `not_inflight`, `no_access`,
  `not_delivery`, `invalid` or an error: say a location can't be shared just now.

A pin that arrives later reaches `POST /rider-location-wake`
(`X-Ordelo-Location`). The peer claims the ticket once, sends the pin, adds a
thread note (`rider_pins`, shown as `last_rider_pin_at` in the fresh order
facts) and finishes the ticket. A failed send is not repeated. Operations:
OrdeloAgent `docs/ordelo-wa-operations.md` section 14.

`send_receipt` (22 Dec 2026) calls `ordelo_wa_receipt_resend` when the customer
asks for a receipt. The app sends the receipt itself, with a **View receipt**
button to the order page (or the order finder), and the model adds one line. SQL
checks the verified sender, so an order finished in an earlier chat thread still
works while its link to the chat is live (up to 23 h 50 min). It can be asked for
any number of times and never uses up the automatic receipt.

- `sent`: already in the chat. `itemised` is false for a chat that may only see
  a summary: no items or prices are sent, and the order page has the full list.
- `choose`: ask which of `order_numbers`. `not_charged`: the hold was released,
  so there is no receipt. `no_access`: use the order finder.
- "Amount paid" appears only once the card is charged; before that the text says
  a hold is placed. It is not a VAT invoice.
- The message ends with how to print: tap **View receipt**, then **Print or save
  PDF** in the order page's Receipt section ("Order summary" while the card is
  only held). These names must match restaurant-frontend `OrderPage.tsx`. The
  line is left out when the button opens the order finder.
- A message over 1,024 characters goes out as plain text with the link, because
  WhatsApp limits messages that have a button.

For the first three tools, an explicit order must already be linked to the chat. If
omitted, the peer tries the linked selection, then the sole open order. Only
escalation can proceed without an order. OrdeloAgent checks access again in SQL.

## Replies and order events

On ordinary model turns, reads in a mixed tool batch usually run first and
other calls in that batch get a result asking the model to reissue them. At
most one mutating tool runs per step. When a save or escalation competes with
an eligible turn-ending reply, the action takes priority so the next reply can
use its result. On a new chat, the prompt asks the welcome card to carry the
support outcome. Order-event model turns expose only `update_customer`.

Receipt quotes are chosen per send rather than added to every message. New
receipts are unquoted. An order-event update uses the stored receipt only if it
belongs to that event's order. Ordinary replies can default to the receipt for
the tracked order; status replies quote only the order they concern.

## Order-started chat and inactivity

On a paid claim with no active chat, the peer starts a thread, seeds the name
from the previous checkpoint when available, sends the paid receipt, then greets
and states the current status without claiming restaurant acceptance prematurely.
Replies resume that thread. Checkout's `customer_name` fallback is normally null
because checkout stores a synthetic W-key, not a typed name.

A returned collection ready-at or ready-to-collect order-event update includes the restaurant's validated public
phone and name, or a generic contact line, and releases that order from chat retention. Later events preserve the
release; the menu and entry gate open immediately unless another unreleased order retains the chat. Status replies
are unchanged. The normal inactivity notice remains in place for chats with a customer message.

Unpaid checkout events never create a chat, retain it or block the menu. The
stale job and peer recheck use the same close-due predicate: the later of idle
expiry and qualifying checkout activity plus grace (0–30 minutes, default 15).
Unpaid order activity counts only within its 35-minute acceptance window; the
24-hour cap overrides retention and grace. Old checkpoints already retained by
an unpaid order release only at that cap. See [ADR-0033](adr/0033-ordelo-unpaid-checkouts-not-chat-orders.md).

## Check status

A generic or per-order **Check status** tap runs the model, forced to call
`order_status` first for fresh authorised chat orders. No result leads to the menu
flow (a location choice when no shopping location is known); one result gets a
status answer. Several get per-order callbacks: up to three reply buttons, or a
list of up to ten orders. Unpaid checkouts are excluded by the status RPC and
are not mentioned. The prompt forbids payment links and copying a basket.
A tap after closure allocates a new thread. If the model fails or sends nothing,
a deterministic lookup supplies the same menu, status or choices; an ambiguous
send is not retried.

On a `rider_instructions_acknowledged` event, the peer sends a fixed line
without a model call: “Your rider has seen your updated delivery instructions.”
It quotes the matching receipt if stored. The chat checkpoint records sent
acknowledgements to suppress repeats of recent event keys. This is separate
from any due progress update; a save alone never sends the acknowledgement.

If an exception escapes a customer turn before a send attempt, the runner can
send a short retry message. It does not send a second message after an ambiguous
provider attempt and suppresses the fallback when the turn is recognised as
an opt-out. This is not a welcome or model-outage fallback: an ordinary model
failure handled inside the graph can still leave the customer without a reply.

## Code references

```code-ref
file: apps/ordelo_agg/src/ordelo_wa_agent/graph.py
symbol: build_graph
feature: ordelo-whatsapp-support
description: >
  Runs the peer conversation, refreshes open-order facts and routes reads, support actions and replies.
```

```code-ref
file: apps/ordelo_agg/src/ordelo_wa_agent/support_tools.py
symbol: escalate
feature: ordelo-whatsapp-support
description: >
  Resolves the linked order and calls the OrdeloAgent support-case RPC.
```

```code-ref
file: apps/ordelo_agg/src/ordelo_wa_agent/support_tools.py
symbol: resend_receipt
feature: ordelo-whatsapp-support
description: >
  Sends the receipt of a paid order again when the customer asks.
```

```code-ref
file: apps/ordelo_agg/src/ordelo_wa_agent/support_tools.py
symbol: update_instructions
feature: ordelo-whatsapp-support
description: >
  Saves a linked delivery's instructions and returns the confirmed outcome.
```

```code-ref
file: apps/ordelo_agg/src/ordelo_wa_agent/progress.py
symbol: Progress
feature: ordelo-whatsapp-support
description: >
  Reads scoped order facts and sends progress and rider acknowledgements on claimed events.
```
