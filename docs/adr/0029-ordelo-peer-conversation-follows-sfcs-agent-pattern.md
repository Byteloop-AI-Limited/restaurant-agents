# ADR-0029: Ordelo peer conversation follows the SFCS agent pattern

- Status: Accepted
- Date: 2026-12-07
- Note (15 December 2026): the STOP Yes/No card and the STOP lines in the welcome and receipts are superseded by [ADR-0035](0035-retire-ordelo-whatsapp-stop-shortcut.md).
- Decision owners: Restaurant platform owner and maintainers

## Context

The first S1 peer let a deterministic inbound handler answer most customer
messages, sent fixed welcome and fallback cards, screened model input and
output with bespoke text gates, stored a custom `turns` list, and kept order
progress, private releases and idle close on separate wakes outside any graph.
The owner wants the Ordelo WhatsApp chat to behave like the SFCS agent: every
customer message and every event on a linked order runs through one LangGraph
conversation on the chat thread, the agent answers from tool results, and the
customer is given interactive buttons. Nothing was live with real customers, so
the earlier peer paths can be removed rather than migrated.

## Decision

1. The peer's graph owns the whole chat thread. Every inbound customer message,
   including STOP, is recorded in the thread's `messages` and handled by the
   agent. The webhook handler only validates, deduplicates and passes the
   message and WhatsApp display name (`wa_name`) in.
2. The peer mirrors the SFCS state and runner: an app-owned `AgentState` with
   raw `messages` (`add_messages`), `wa_name`, `retain_thread`,
   `ask_for_consent`, saved details and per-linked-order fields, compiled with
   `AsyncPostgresSaver(pool)`. A new thread is seeded with a system message to
   call `send_welcome_message`. There is no deterministic welcome fallback.
3. Every agent reply goes through an action tool that returns `/DoNotRespond`
   (menu link, up to three reply options, a list, or a Yes/No card), with
   `CallbackButtonData` payloads. Storefront lookups and order status are tools
   whose results return to the model, which writes the answer. App code builds
   the ordering URL and button payloads.
4. Amend ADR-0026 decision 2 and its isolation test: the peer may import and
   reuse shared `restaurant_agent_runtime.rest_agent` primitives used by SFCS
   and BNAT (`CallbackButtonData`, `/DoNotRespond` routing, tool-tail repair,
   senders). It still never constructs a `RestaurantRuntime`, `GraphAdapter`
   or Operational Lookup Cache (constitution, Peer applications); tools that
   need the restaurant `ContextSchema` are mirrored in the peer.
5. Supersede ADR-0028's immediate STOP: STOP gets a Yes/No card from the agent
   (the same card from the graph fallback during a model outage) and the
   opt-out runs in the callback on Yes. Until the customer taps, updates
   continue with a reminder. Supersede ADR-0028's idle wake: ORDELO_WA threads
   join `job_terminate_stale_active_threads` selection by the checkpoint's
   `retain_thread` and are posted to an SFCS-style
   `terminate-stale-active-threads` route, where the agent asks for marketing
   consent (`ask_for_consent`) or terminates.
6. Supersede ADR-0027's hash-only property for chat sends: the order-page
   check code, private order-page link and delivery handover code are written
   into `AgentState` with `state_update_dict` and sent by the graph's tool. The
   owner accepts that these secrets persist in checkpoints because the
   database is access-controlled.
7. An order event enters only the chat thread recorded on the order's
   subscription (set when the chat's ordering link or invitation created it),
   never one chosen by phone number. Events carry a monotonic version; late or
   duplicate versions do not change state. The event run is `persist_only`
   (no model) and sends the existing update when one is due.

**Amendment (owner, 7 December 2026), decision 5 / D11:** for ORDELO_WA threads the stale-thread job decides retention from database facts, not the checkpoint. A thread is retained while a live subscription on that chat thread (`ordelo_wa_subscription.chat_thread_id` = thread, not stopped, not expired) has an open order (`ordelo_wa_progress_state` not delivered, collected or cancelled), or while an unused ordering link issued from it (`ordelo_wa_entry.chat_thread_id` = thread, unclaimed, unexpired, created under 2 hours ago) exists; otherwise it is eligible after 10 minutes idle. Restaurant threads keep the checkpoint rule. The peer keeps `retain_thread` in `AgentState` for the agent's own reasoning, but the job no longer reads it for ORDELO_WA. Never matched by phone number. Why: a customer who checks out more than 10 minutes after their last chat message would otherwise have a closed chat thread and get no order updates. OrdeloAgent `ordelo_datamodels/agent_threads/job_terminate_stale_active_threads.sql` implements it.

**Amendment (owner, 7 December 2026, later the same day), decision 5 / D11:** an unused ordering link no longer retains the thread, because it kept every chat that had received a link open for 2 hours. A link now retains only once a `?via=wa` checkout has claimed it (`ordelo_wa_entry.claimed_thread_id`) and that checkout session (`web_session_meta.expires_at`) is still live. Opening the link is not recorded server-side, so the claim is the earliest usable signal. The idle timeout is `ordelo_config` `ORDELO_WA_STALE_ACTIVE_THREADS_MINUTES` (default 10), read through `ordelo_wa_stale_minutes()` by both the job and the peer's re-check. When `terminate_conversation` closes a thread, the peer sends the fixed `messages.INACTIVITY_CLOSED` notice. Consequence: if a customer waits past the timeout before starting checkout, the chat closes first and that order's updates will not reach the closed thread.

**Amendment (owner, 16 December 2026):** A returned collection ready-at or ready-to-collect event update releases
that linked order from checkpoint retention, even before collection. The release survives later events; other open,
unreleased orders still retain the chat. The pushed update includes the restaurant contact line, with a generic
fallback. The existing inactivity notice is unchanged.

**Amendment (owner, 8 December 2026), decisions 5, 7 and 8 / D7, D8, D11:** supersedes the two retention amendments above and the "never by phone number" rule. (1) An order's updates, details, private order link and handover code go to the destination phone's *current* ORDELO_WA chat thread (the one active thread for that phone), started if none is open, resolved inside each claim under the allocator's per-phone lock. New subscriptions and ordering links record the destination without a thread ID. Legacy thread ID columns and RPC parameters remain pending cleanup. Another customer's order still cannot reach a thread, because the thread is always the order's own destination phone's. (2) Retention follows the SFCS checkpoint rule: the stale-thread job reads `retain_thread` for ORDELO_WA as for restaurants; the peer sets it while any linked order is not delivered, collected or cancelled, and STOP clears it. There is no ORDELO_WA-specific retention SQL. (3) A 24-hour idle cap closes an ORDELO_WA thread whatever `retain_thread` says, silently (no model run, no notice, no marketing question). (4) A thread started by an order update begins with the order (`welcomed` set, one SystemMessage), with no greeting. (5) The inactivity notice is sent only when the thread holds a customer message (`HumanMessage`); order-only threads close silently. Why: a customer who paid after their chat had idled out got no updates at all, and holding chats open for links kept every chat open for hours. A new thread carries the order context. The earlier chat history stays in its original thread. Plan: OrdeloAgent [thread resolution and retention](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/ordelo-wa-conversation/thread-resolution-and-retention.md).

## Handover amendment (17 December 2026)

For chat-originated orders the buyer must explicitly opt in for that order;
invitation-linked orders keep the live order-page proof rule (ADR-0027).
The assignment or first visible pickup update claims against its expected
current dispatch and sends the code and progress together without the model.
Neither the code nor its hash enters the checkpoint or conversation history;
the history records only a fixed secret-free acknowledgement. A late proof
release remains a separate private checkpoint send under decision 6. Pending
assignment updates take priority over late releases, and ambiguous sends are
unconfirmed and never retried. New assignments can receive the code again.

**Amendment (owner, 17 December 2026, later the same day): the agent sees the delivery code.** Supersedes the
"without the model" and "neither the code nor its hash enters the checkpoint" sentences above, for the customer's
delivery (handover) code only. Every code-bearing update is an agent event run like any other order event: the event
SystemMessage carries the fixed wording with the code and a fact line (`progress.DELIVERY_CODE_FACT`), only
`update_customer` is bound, the `ThreadedSender` appends the code line if the model's text lacks the code, and the
fixed wording is sent and recorded when no send was attempted. This applies to the combined assignment/pickup update
and to the late proof release (`Progress._late_code`), which no longer goes through `private_details`. The code
therefore persists in the conversation history and is sent to the model provider, and the prompt lets the agent repeat
that order's code when the customer asks. Why: the customer must be able to ask "what's my code?" later and the agent
must know what it already sent; all customer updates go through the agent. The check code, order details and private
link remain fixed sends from the `send_private_details` node, now recorded in history without their values. The
dispatch-scoped claim, the opt-in and proof gates, and the rider agent's never-reveal rule are unchanged.

## Conversation accuracy amendment (8 December 2026)

A customer turn uses one aware UTC instant for timing, with London display. Scoped `ordelo_wa_status` reads supply current order facts and optional timestamps. The peer distinguishes restaurant pickup, collection and delivery arrival. **Check status** on a new order card selects that order after revalidation. Old cards can ask which linked order the customer means. The read projection stays out of the order-event milestone.

The welcome has a single linked-order updates and STOP line. **Open menu** leads to the validated shopping location or a postcode prompt with **Share location** first and **Browse towns** second. Native location replies use the existing webhook and postcode hint. A service-only read supplies the saved town. The website owns restaurant choice, postcode confirmation and verification for previous orders outside the chat scope.

## Proposed amendment (8 December 2026): order events run the agent

Status: **Proposed.** It becomes Accepted when phase P2 (the agent runs on order events; OrdeloAgent `docs/adr/0020-order-progress-is-one-projection-woken-by-a-database-signal.md`) is live-checked. It supersedes decision 7's "persist_only (no model)" and decision 4's "mirrored in the peer" for `update_customer`.

- **Payment receipt.** On the first paid claim, the peer sends the payment receipt directly, with no model. The receipt shows the order, restaurant, mode, items, fees, "Payment received (hold placed)", Track order and the STOP line, and is claimed at most once in SQL. The peer then writes `reply_to_msg_id` and `order_number` with `state_update_dict`, and records the receipt's contents as a SystemMessage. This is the same sequence as the SFCS `payment_complete` webhook.
- **A due order event** runs the agent:
  - The event's facts and the owner's wording-table phrase go into the thread as a SystemMessage.
  - The model is bound to `update_customer` alone and writes the update under the style rules.
  - `update_customer` is the RT tool, **imported as is**. The peer's `RunContext` supplies `recipient` and a `wa_client` send adapter.
  - Every peer send replies to `reply_to_msg_id` while it is set.
- **A model failure** sends the wording-table text once as a fallback. A send attempt that raised is never followed by a fallback (OrdeloAgent ADR 0006).
- **An event that is not due** stays persist-only.
- **A terminal event** clears `order_number` and `reply_to_msg_id` after its update has been sent.
- The version guard, the claim-supplied thread, at-most-once per ticket and the STOP rules are unchanged.
- The peer still never constructs `RestaurantRuntime`, `GraphAdapter` or `OperationalLookupCache`.

## Consequences

- One-use tokens (`ORDELO-INV-`, `ORDELO-ME-`; `ORDELO-RETURN-` was retired by
  [ADR-0031](0031-ordelo-claimed-link-proves-chat-for-saved-details.md)) are the only
  inbound text kept out of `messages`; they are routed to their tool and
  recorded as a placeholder.
- A model outage stops new conversations (no welcome) and ordinary answers;
  STOP still gets its card and order events still update the thread.
- `/progress-wake`, `/conversation-idle-wake`, `ordelo_wa_idle_threads`,
  `ordelo_wa_thread_held`, `ordelo_wa_idle_claim`, the turns store and the
  text screens are removed; old-shape ORDELO_WA threads are closed at release.
- Plan and work order: OrdeloAgent
  [agent and threads](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/ordelo-wa-conversation/agent-and-threads.md) ("Owner decisions,
  7 December 2026: the SFCS pattern").

**Amendment (12 December 2026), WhatsApp support release:** on open-order
customer turns the peer tries to refresh scoped status before the first model
call. Customer support actions use OrdeloAgent's service-role RPCs and take
priority over turn-ending replies in the same mutating batch. A rider's
acknowledgement uses a fixed send; order-event sends quote only the matching
stored receipt rather than quoting on every send. An exception escaping the
customer turn can trigger a retry message before any send attempt; this is
not a deterministic welcome or a fallback for model errors handled inside the
graph. See the [support guide](../ordelo_whatsapp_support.md). This amendment
records checked-in behaviour, not live acceptance of the P2 proposal above.

**Amendment (14 December 2026), rider location:** `share_rider_location` is a
mutating customer-only tool, like `update_delivery_instructions`. A location
pin found in the turn is sent by the tool itself, and the model then writes one
short line from the result. A pin that arrives after the turn is sent without a
model run, through the one-time `/rider-location-wake` ticket, with a thread
note written by `persist_only`. The anti-spam rules live in OrdeloAgent SQL
(`wa_location_demand`), not in the peer. See the
[support guide](../ordelo_whatsapp_support.md).

