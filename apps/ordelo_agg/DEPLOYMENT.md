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

## Database access

Since the conversation release the peer also opens a direct Postgres pool (`sbase_ordelo_db_uri`, the same `PgSetting` as the REST client) for its conversation threads and LangGraph checkpoints. The Fly app must be able to reach that DSN. Without it no conversation runs: the graph cannot allocate a thread or checkpoint, nothing is sent and each turn logs `customer turn failed`. Apply `OrdeloAgent ordelo_datamodels/agent_threads/ordelo_wa_threads.sql` and `thread_management/thread_recipient_width.sql` before deploying this image.

## Run locally

```bash
scripts/run-agent.sh --app ordelo_agg   # port 3101; use another port if a restaurant app is running
```

## Disable and roll back

**Version guard.** For full-release rollout, mixed versions or an unknown manifest, follow [full-release cutover and mixed-version recovery](../../../OrdeloAgent/plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery). A previous image is eligible only if the manifest proves both STOP effects and compatible grants, quote guards and payment ownership across the restored routes. If no dual-STOP-capable path is available, isolate both Meta ingress and outbound wakes and record opt-out unavailability. Keep the member command unregistered and denied on restore. Restore compatible signed guest profile operations only under the manifest.

The instructions below apply only to a verified ADR-0029 (graph) deployment and matching SQL, grants and callers. The [dated operations runbook](../../../OrdeloAgent/docs/ordelo-wa-operations.md#3-stop-sends) uses the old `ordelo_wa_stop`, which stops order updates only.

Point the Ordelo number's webhook away from this app. Roll back with `fly deploy` of the previous image.
There is no config switch (owner, 7 December 2026). For an immediate pause without a deploy, use the emergency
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
The request carries no customer data. The peer sends only progress and pickup estimates using the same
WhatsApp client as the shopping reply. The order-event and details paths need no additional secret (the saved-address
command secrets are listed below).

Progress is live for every web order once deployed (no switch). Saved details (S1a): a message carrying
`ORDELO-ME-<token>` from a checkout page is claimed with `ordelo_wa_profile_check_claim`, and the peer replies in that
chat with a 6-digit code (never logged); OrdeloAgent `ordering/ordelo_wa_profile.sql` owns the rules and limits.
A provider acceptance is not evidence of delivery. The peer does not retry an ambiguous send.


## Planned coordinated release

### Storefront discovery and pre-checkout saved addresses

The Ordelo peer reads the public catalogue, menus, dated hours and eligibility
views from the same HTTPS storefront as the menu card
(`RESTAURANT_MENU_APP_URL`). Discovery uses no shared credential. The peer
limits reads; a failed lookup returns `{"error": "unavailable"}` to the model, which answers from that result.

For the pre-checkout guest flow, set `ordelo_profile_command_origin` to the
approved OrdeloAgent HTTPS origin. The current assertion key ID and key
(`ordelo_profile_command_current_id` and `ordelo_profile_command_current_key`)
match the backend, and `ordelo_profile_command_replay_key` stays stable across
signature-key changes. Keep the browser and code-digest credentials with their
respective backend callers. Verify guest proof and both SQL capability roles
before enabling peer issuance. The guest must enter the WhatsApp code and
matching full postcode in the browser before seeing the address.

This guide describes the ADR-0029 graph peer. For the next deployment, use the [cross-project implementation and release plan](../../../OrdeloAgent/plans/ordelo-wa-conversation/technical-implementation.md) to align the peer image, SQL contracts, backend, storefront and payment configuration. Record the actual revisions and approved disable/restore controls in the [release manifest](../../../OrdeloAgent/plans/ordelo-wa-conversation/release-readiness.md#revision-manifest-and-preflight).

The peer maintainer records the selected model, scoped credential reference and measured runtime limits. The storefront owner records the public storefront origin and read contract. The release lead sets and verifies greeting, follow-up and fallback thresholds and zero scope violations. Use the [proposed starting values in master §1](../../../OrdeloAgent/plans/ordelo-wa-conversation/technical-implementation.md#1-extend-the-existing-peer-entrypoint). Without model settings customer turns fail as in SFCS (no fixed reply); the STOP Yes/No card and order-event and details wakes still run.

The coordinated release enables signed `profile.return.issue` and `profile.return.challenge.claim` for guest saved details. Membership work is limited to the provider-neutral schema, verified-principal and authorization contracts, and offline checks. The candidate has no member issuer, email/SMTP dependency, member traffic, buyer cookies or history collection. Keep `member.challenge.claim` off the dispatcher and deny it even with a valid signature. [G7 boundary](../../../OrdeloAgent/plans/ordelo-wa-conversation/release-readiness.md#membership-preparation-and-g7)

## Conversation graph (7 December 2026, ADR-0029)

The peer follows the SFCS agent pattern. The webhook handler (`inbound.py`) only validates the inbox, sender and
message id, dedupes, and passes the message and WhatsApp display name into the graph (`graph.py`, run by
`runner.py` on `ordelo_wa_thread_for_turn` threads with `AsyncPostgresSaver`). Every message, STOP included, is
recorded in the thread. A new thread is seeded with `Call tool send_welcome_message`; the model sends one welcome
card ("Hi, <name>! Welcome to Ordelo.", the answer to the first message, Open menu). There is no deterministic welcome
fallback. Replies go through action tools (menu link, up to 3 buttons, list, Yes/No); facts come from lookup tools
(towns, restaurants, menu search, hours, eligibility, order status). STOP always gets a Yes/No card, also during a
model outage; only Yes runs the opt-out. ORDELO-INV/ME/RETURN tokens go straight to their tool out of band.

Order events update the linked order in the checkpoint without a model call and send the update text only when the
claim says `update_due`. `retain_thread` stays true while a linked order is open. Stale threads arrive from
`job_terminate_stale_active_threads_new()` at `POST /thread-hooks/ORDELO_WA/terminate-stale-active-threads`
(SFCS body, 202); the agent then asks for marketing consent or closes the thread.

Apply the matching OrdeloAgent SQL (order-event queue, chat_thread_id columns, stale-thread job) before this image.
