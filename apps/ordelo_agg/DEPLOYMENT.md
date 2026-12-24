# Ordelo WhatsApp peer (ORDELO_WA) deployment

A Peer Application, not a restaurant (ADR-0026). It is deployed and rolled back on its own; it is not
part of the restaurant coordinated release or the Project Cache Reset set.

## Before the first deploy (owner)

1. A dedicated Ordelo WhatsApp number and its WABA app. Put its settings in the agent secret under the
   `ordelo_wa_waa_*` namespace (`waa_account_id`, `waa_business_account_id`, `waa_token`, `waa_phone_id`,
   `waa_callback_url`, `waa_verify_token`, `waa_app_id`, `waa_app_secret`, `waa_private_key_password`).
   Startup fails if any is missing; there is no fallback to another number.
2. In the same secret: the `sbase_ordelo_*` values the restaurant apps already use (the peer reads
   `ordelo_config` with them), and optionally `ordelo_wa_towns`: a comma list of town slugs that must match
   restaurant-frontend's towns. No shared secret and no URLs.
3. `ordelo_config.RESTAURANT_MENU_APP_URL` must be the storefront's https base (it already is for the web
   storefront). A shopping message gets `<that base>/town/<slug>?via=wa`, or `/town?via=wa` without a
   recognised town (owner decision, 6 December 2026: no entry code; anyone opening the link starts a fresh
   order).

## Deploy

```bash
scripts/deploy-agent.sh --app ordelo_agg
```

This runs `fly deploy . --config apps/ordelo_agg/fly.toml --build-arg APP_PACKAGE=ordelo-wa-agent --ha=false`.

Point the Ordelo number's webhook at this app by hand, for this number only. Check `GET /healthz` and
`GET /identity` (`{"app":"ORDELO_WA","waba_namespace":"ordelo_wa"}`).

## Unpaid checkout and inactivity release (14 Dec 2026)

Apply the OrdeloAgent SQL before deploying the peer that calls the new close-due
predicate. That SQL was applied live at about 18:05 UTC; it is ahead of the
committed files. The updated peer was verified locally but Fly `ordelo-wa-agg`
still runs the old code: deploy the peer to complete the release. The old peer
is SQL-compatible but can retain an unpaid order already in an active chat and
block its menu, lacks the order-started greeting, and can return the generic
Check status button. See [ADR-0033](../../docs/adr/0033-ordelo-unpaid-checkouts-not-chat-orders.md)
and the [run report](../../../OrdeloAgent/docs/releases/verify-test-order-local-setup-2026-12-14-ordelo-wa-unpaid-checkout.md).

## WhatsApp public hold

Set `ORDELO_WA_HOLD` in the Ordelo WhatsApp peer's process environment.
The app reads it at startup. The only values are `on` and `off`. Unset defaults
to `off`. The peer's [Fly manifest](fly.toml) sets it to `off` since the launch on
16 December 2026. A Fly secret of the same name exists on the app and overrides the
manifest; check it with `fly secrets list` before relying on the file.

| Value | Behavior |
| --- | --- |
| `on` | Overwatch numbers in `ordelo_config.overwatch_list` can use the assistant. Public senders receive the hold card, once per ten minutes per app process. |
| `off` | Public senders reach the ordinary conversation handlers. |

The pre-launch card greets the sender by their WhatsApp display name when available,
announces 16 December and links to `/town/orpington?via=wa`.
During an authorized pre-launch canary, send a greeting from a public number, open
the Orpington menu and confirm that an Overwatch number reaches the assistant.

To change the hold, set the Fly secret, or remove the secret and set `ORDELO_WA_HOLD`
in `fly.toml`, then apply the peer deployment command above. The setting takes effect
when the peer starts with the new environment. Send a greeting from a public number and
confirm the result.

Keep the hold handlers and tests for reuse. Before turning it back on for
maintenance or another event, replace `HOLD_WELCOME` and `HOLD_NO_LINK` in
[messages.py](src/ordelo_wa_agent/messages.py) with current copy. If the
destination changes, update `HOLD_TOWN` in [hold.py](src/ordelo_wa_agent/hold.py)
and verify the CTA in the webhook test.

Apply [the hold interaction SQL](../../../OrdeloAgent/ordelo_datamodels/ordering/ordelo_wa_hold_interaction.sql)
before deploying a peer that records senders. Capture uses the same incoming
message and WhatsApp profile name as the welcome card. The existing PyWA
webhook policy applies to both. [Webhook policy](../../docs/adr/0022-disable-webhook-signature-validation.md)

Run this read-only report as the database owner. It counts one row per public
WhatsApp number that sent a message after capture started. `wa_name` holds
the first usable WhatsApp display name when available. The capture excludes
Overwatch, callback taps and menu visits. Turning hold off preserves the report.

```sql
SELECT count(*) AS unique_whatsapp_numbers
FROM public.ordelo_wa_hold_interaction
WHERE campaign_key = 'pre-launch-interactions';
```

For an unmeasured maintenance hold, set `HOLD_CAMPAIGN = None` in [hold.py](src/ordelo_wa_agent/hold.py).
Use a fresh campaign key for another measured hold. Restrict access to
individual numbers and names and agree retention with the database owner.

The app and WhatsApp webhook must stay reachable to send the card. Hold mode
intercepts public inbound messages and card taps, including withdrawal requests
(such as "no more offers", "stop updates" or a bare STOP) and Check status, while
outbound order-event wakes and storefront ordering continue. So withdrawal does not
work during a hold; check it with the hold switched off (ADR-0035).
See [ADR-0032](../../docs/adr/0032-ordelo-wa-prelaunch-guard.md).

## Database access

The peer opens a direct Postgres pool (`sbase_ordelo_db_uri`, the same
`PgSetting` as the REST client) for chat threads and LangGraph checkpoints.
The Fly app must be able to reach that DSN. Without it the graph cannot
allocate a thread or checkpoint. A failed customer turn can log
`customer turn failed` and send the runner's retry message, but cannot answer
from the conversation. Apply OrdeloAgent's
`ordelo_datamodels/agent_threads/ordelo_wa_threads.sql` and
`thread_management/thread_recipient_width.sql` before deploying this image.

## Run locally

```bash
scripts/run-agent.sh --app ordelo_agg   # port 3101; use another port if a restaurant app is running
```

## Inspect a saved WhatsApp thread

In the peer's [local Swagger](http://localhost:3101/docs), execute
`GET /thread-hooks/debug-state-by-thread` with the full `ORDELO_WA-<uuid>`.
The route requires a direct loopback request and returns `404` through the
public tunnel.
The JSON response includes the active flag and the latest saved graph state,
including saved messages. A thread with a row and no checkpoint has an empty
state. Unknown IDs and IDs owned by another app return `404`.

## Disable and roll back

**Version guard.** For full-release rollout, mixed versions or an unknown manifest, follow [full-release cutover and mixed-version recovery](../../../OrdeloAgent/plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery). A previous image is eligible only if the manifest proves both withdrawal effects (order-only `ordelo_wa_stop` and `ordelo_wa_dual_stop`) and compatible grants, quote guards and payment ownership across the restored routes. The pre-ADR-0035 image still advertises STOP and handles it with its Yes/No card, so it is a valid rollback; keep `ordelo_wa_marketing_withdraw`, `ordelo_wa_stop` and `ordelo_wa_dual_stop` and all suppression records in place. If no dual-STOP-capable path is available, isolate both Meta ingress and outbound wakes and record opt-out unavailability. Keep the member command unregistered and denied on restore.
The instructions below apply only to a verified ADR-0029 (graph) deployment and matching SQL, grants and callers. The [dated operations runbook](../../../OrdeloAgent/docs/ordelo-wa-operations.md#3-stop-sends) uses the old `ordelo_wa_stop`, which stops order updates only.

### Release order for the STOP retirement (ADR-0035)

1. Apply OrdeloAgent `notifications/ordelo_wa_consent.sql` (adds `ordelo_wa_marketing_withdraw`, granted to
   `service_role`) **before** the peer deploy; the new peer calls it.
2. Deploy the peer.
3. Deploy the storefront (STOP copy removed from the checkout hint and order-status panel).

Rollback: redeploy the previous peer image (its STOP card still works) and the previous storefront; no SQL
rollback. Roll back application builds independently of consent records.

Withdrawal behaviour: a clear "no more offers" request calls `ordelo_wa_marketing_withdraw` (marketing only;
order updates continue) without the model. "Stop updates" or "unsubscribe from updates" calls `ordelo_wa_stop` directly
(order updates only, including expiry of private order-page grants). "Stop all messages" calls
`ordelo_wa_dual_stop` directly. A bare STOP or "unsubscribe" gets a plain-language question and no write; a short answer straight after it ("offers", "updates", "all") acts without the model. Paraphrases use the
model tool `withdraw_marketing`. Acknowledgements follow a successful write. Nothing advertises STOP, and
`send.drop_stop_instructions` strips any "reply STOP" sentence. Cards issued before the release are still
honoured; remove that callback and the `runner.py` `pending_stop` guard after 24 hours and the rollback window.

Point the Ordelo number's webhook away from this app. Roll back with `fly deploy` of the previous image.
Outbound sends have no config switch (owner, 7 December 2026). For an immediate pause without a deploy, use the emergency
RPC revoke in OrdeloAgent `docs/ordelo-wa-operations.md` §3 before rolling back the peer.
The storefront and tracking page continue serving existing orders. Keep the additive SQL and attributed Sales
readers in place for committed orders.

## Order progress

Apply OrdeloAgent's `ordering/ordelo_wa_order.sql`, `notifications/ordelo_wa_progress.sql`, and
`admin_dashboard/ordelo_wa_sales.sql` before activating the feature. The backend resolves
`ordelo_config.ORDELO_WA_APP_URL`. It reads the bound public number at `GET /web-chat` and wakes a
specific order event at `POST /order-event-wake` (header `X-Ordelo-Event: <ticket uuid>`, 204, processed in the
background) and order details at `POST /details-wake` (`X-Ordelo-Details`). The peer claims each ticket by
service-role RPC (`ordelo_wa_order_event_claim` / `_finish`, `ordelo_wa_rich_claim`, `ordelo_wa_private_link_claim`,
`ordelo_wa_handover_claim`); only the claim supplies the destination and the exact linked chat thread.
`/progress-wake` and `/conversation-idle-wake` no longer exist.
The wake request carries no customer data. On order-event wakes the peer sends
claimed receipts, due progress (including pickup estimates) and fixed rider
acknowledgements using the same WhatsApp client as the shopping reply. The
order-event, details, saved-details and entry-status paths need no additional secret.

Progress is live for every web order once deployed (no switch). Saved details (S1a): a message carrying
`ORDELO-ME-<token>` from a checkout page is claimed with `ordelo_wa_profile_check_claim`, and the peer replies in that
chat with a 6-digit code (never logged); OrdeloAgent `ordering/ordelo_wa_profile.sql` owns the rules and limits.
A provider acceptance is not evidence of delivery. The peer does not retry an ambiguous send.


## WhatsApp support release

Before deploying the peer, have the OrdeloAgent owner apply and verify:

1. [`migrations/restaurant_public_phone.sql`](../../../OrdeloAgent/ordelo_datamodels/migrations/restaurant_public_phone.sql)
   for `restaurant_master.public_phone`. Check the public numbers for the
   restaurants being launched.
2. The matching [`notifications/order_progress.sql`](../../../OrdeloAgent/ordelo_datamodels/notifications/order_progress.sql)
   and [`notifications/ordelo_wa_progress.sql`](../../../OrdeloAgent/ordelo_datamodels/notifications/ordelo_wa_progress.sql)
   for the updated `ordelo_wa_status` pickup, payment and contact fields.
3. [`notifications/ordelo_wa_support_case.sql`](../../../OrdeloAgent/ordelo_datamodels/notifications/ordelo_wa_support_case.sql)
   and [`ordering/rider_instruction_update.sql`](../../../OrdeloAgent/ordelo_datamodels/ordering/rider_instruction_update.sql)
   with their service-role grants.

Deploy the matching OrdeloAgent support routes and rider acknowledgement
handler before the peer. The peer calls `ordelo_wa_support_raise` and
`rider_instruction_save`; SQL queues the ticketed POSTs to OrdeloAgent's
`/customer-support/overwatch-alert` and `/customer-support/rider-instructions`.
Confirm the database's existing `ORDELO_APP_URL` points to that deployment.
An RPC success does not prove the alert or instruction reached its recipient.
See the [support flow](../../docs/ordelo_whatsapp_support.md).

### Receipt on request (22 Dec 2026)

Apply [`notifications/ordelo_wa_receipt.sql`](../../../OrdeloAgent/ordelo_datamodels/notifications/ordelo_wa_receipt.sql)
before deploying the peer: the `send_receipt` tool calls `ordelo_wa_receipt_resend`.
Without it the customer is not sent a receipt when they ask. The automatic receipt
does not depend on it. Stop: OrdeloAgent `docs/ordelo-wa-operations.md` section 15.

### Rider location (14 Dec 2026)

Apply [`rider_location/wa_location.sql`](../../../OrdeloAgent/ordelo_datamodels/rider_location/wa_location.sql)
(the `ordelo_wa` requester and `wa_location_demand`) and
[`rider_location/ordelo_wa_rider_location.sql`](../../../OrdeloAgent/ordelo_datamodels/rider_location/ordelo_wa_rider_location.sql),
then deploy OrdeloAgent (`/customer-support/rider-location`, the wake on
fulfilment and the sweep re-wake), then the peer. The peer adds
`POST /rider-location-wake` (header `X-Ordelo-Location: <ticket uuid>`, 204,
processed in the background); OrdeloAgent reaches it through
`ORDELO_WA_APP_URL`. Applied to live on 14 Dec 2026.

## Planned coordinated release

### Storefront discovery

The Ordelo peer reads the public catalogue, menus, dated hours and eligibility
views from the same HTTPS storefront as the menu card
(`RESTAURANT_MENU_APP_URL`). Discovery uses no shared credential. The peer
limits reads; a failed lookup returns `{"error": "unavailable"}` to the model, which answers from that result.

### Shopping-link in-progress check (ADR-0030)

OrdeloAgent calls `POST /entry-status` with `{"token_hash": "<64 hex>"}` when a shopping link opens and at
checkout start. The peer resolves the chat with `ordelo_wa_entry_destination` (OrdeloAgent
`ordering/ordelo_wa_entry.sql`, owner pool), reads that chat's current thread and answers
`{"result": "clear"}` or `{"result": "in_progress", "order_number", "chat_number"}`. It needs no auth header and no
setting. The internal budget is 1.5 s. Any error returns 503, and OrdeloAgent then lets the customer through. The
customer's phone number is never returned or logged. Log marker: `ordelo_wa: entry_status result=<in_progress|clear|error>`.
Apply `ordering/ordelo_wa_entry.sql` before deploying this route.

This guide describes the ADR-0029 graph peer. For the next deployment, use the [cross-project implementation and release plan](../../../OrdeloAgent/plans/ordelo-wa-conversation/technical-implementation.md) to align the peer image, SQL contracts, backend, storefront and payment configuration. Record the actual revisions and approved disable/restore controls in the [release manifest](../../../OrdeloAgent/plans/ordelo-wa-conversation/release-readiness.md#revision-manifest-and-preflight).

The peer maintainer records the selected model, scoped credential reference and measured runtime limits. The storefront owner records the public storefront origin and read contract. The release lead sets and verifies greeting, follow-up and fallback thresholds and zero scope violations. Use the [proposed starting values in master §1](../../../OrdeloAgent/plans/ordelo-wa-conversation/technical-implementation.md#1-extend-the-existing-peer-entrypoint). Without model settings, ordinary model replies are unavailable; clear withdrawal requests, the
bare-STOP clarification and order-event and details wakes still run. The runner's retry
message is only for an exception that escapes the turn before a send attempt,
not for a model error handled in the graph.

Membership work is limited to the provider-neutral schema, verified-principal and authorization contracts, and offline checks. The candidate has no member issuer, email/SMTP dependency, member traffic, buyer cookies or history collection. Keep `member.challenge.claim` off the dispatcher and deny it even with a valid signature. [G7 boundary](../../../OrdeloAgent/plans/ordelo-wa-conversation/release-readiness.md#membership-preparation-and-g7)

## Conversation graph (7 December 2026, ADR-0029)

The peer follows the SFCS agent pattern. The webhook handler (`inbound.py`) only validates the inbox, sender and
message id, dedupes, and passes updates admitted to the conversation and their WhatsApp display names into the graph (`graph.py`, run by
`runner.py` on `ordelo_wa_thread_for_turn` threads with `AsyncPostgresSaver`). Every message, withdrawal requests included, is
recorded in the thread. A new thread is seeded with `Call tool send_welcome_message`; the model sends one welcome
card ("Hi, <name>! Welcome to Ordelo.", the answer to the first message, Open menu). There is no deterministic welcome
fallback. The graph can send text or use reply tools (menu link, up to three
buttons, list, Yes/No). Facts come from lookup tools (towns, restaurants, menu
search, hours, eligibility and order status). Withdrawal is routed by intent and
acts without the model (ADR-0035; no STOP card is issued). ORDELO-INV/ME tokens go straight to their tool out of band.

The order-event claim resolves the subscription destination to the current
ORDELO_WA thread and starts one if needed. Order-started threads skip the
welcome. The peer sends a claimed receipt directly. For a due update the graph
uses only `update_customer`; if no send was attempted, the peer sends fixed
progress wording. An event with no due update is recorded without the model.
A rider acknowledgement can send its own fixed line, quoting only that order's
stored receipt if available. Rich details, private links and handover claims
resolve their destination the same way.

The latest root checkpoint's `retain_thread` stays true while an open linked paid order has not been released.
A returned ready-at or ready-to-collect update releases that collection order, adds the restaurant contact sentence,
and immediately permits another order unless another unreleased order retains the chat. Later events preserve release.
Stale candidates arrive
from `job_terminate_stale_active_threads_new()` at `POST /thread-hooks/ORDELO_WA/terminate-stale-active-threads`
(SFCS body, 202). After the configured idle period (default 10 minutes), the peer asks for consent when due or
closes with a notice if the customer wrote in the thread. At 24 hours the peer closes silently, regardless of
the checkpoint flag or pending card.

Apply the matching OrdeloAgent SQL for the destination allocator, sending claims, entry flow and stale-thread
job before deploying this image.
