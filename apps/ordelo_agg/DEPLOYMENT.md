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

Since the conversation release the peer also opens a direct Postgres pool (`sbase_ordelo_db_uri`, the same `PgSetting` as the REST client) for its conversation threads and LangGraph checkpoints. The Fly app must be able to reach that DSN. Without it, the menu card still sends and only the thread record fails (logged as `conversation record failed`). Apply `OrdeloAgent ordelo_datamodels/agent_threads/ordelo_wa_threads.sql` and `thread_management/thread_recipient_width.sql` before deploying this image.

## Run locally

```bash
scripts/run-agent.sh --app ordelo_agg   # port 3101; use another port if a restaurant app is running
```

## Disable and roll back

**Version guard.** For full-release rollout, mixed versions or an unknown manifest, follow [full-release cutover and mixed-version recovery](../../../OrdeloAgent/plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery). A previous image is eligible only if the manifest proves both STOP effects and compatible grants, quote guards and payment ownership across the restored routes. If no dual-STOP-capable path is available, isolate both Meta ingress and outbound wakes and record opt-out unavailability. Keep the member command unregistered and denied on restore. Restore compatible signed guest profile operations only under the manifest.

The instructions below apply only to a verified fixed-reply deployment and matching SQL, grants and callers. The [dated operations runbook](../../../OrdeloAgent/docs/ordelo-wa-operations.md#3-stop-sends) uses the old `ordelo_wa_stop`, which stops order updates only.

Point the Ordelo number's webhook away from this app. Roll back with `fly deploy` of the previous image.
There is no config switch (owner, 7 December 2026). For an immediate pause without a deploy, use the emergency
RPC revoke in OrdeloAgent `docs/ordelo-wa-operations.md` §3 before rolling back the peer.
The storefront and tracking page continue serving existing orders. Keep the additive SQL and attributed Sales
readers in place for committed orders.

## Order progress

Apply OrdeloAgent's `ordering/ordelo_wa_order.sql`, `notifications/ordelo_wa_progress.sql`, and
`admin_dashboard/ordelo_wa_sales.sql` before activating the feature. The backend resolves
`ordelo_config.ORDELO_WA_APP_URL`. It reads the bound public number at `GET /web-chat` and wakes a
specific delivery at `POST /progress-wake` using a random ticket. The peer claims that ticket by service-role RPC.
The request carries no customer data. The peer sends only progress and pickup estimates using the same
WhatsApp client as the shopping reply. No additional environment secret is required.

Progress is live for every web order once deployed (no switch). Saved details (S1a): a message carrying
`ORDELO-ME-<token>` from a checkout page is claimed with `ordelo_wa_profile_check_claim`, and the peer replies in that
chat with a 6-digit code (never logged); OrdeloAgent `ordering/ordelo_wa_profile.sql` owns the rules and limits.
A provider acceptance is not evidence of delivery. The peer does not retry an ambiguous send.


## Planned coordinated release

This guide describes the fixed-reply peer. For the next deployment, use the [cross-project implementation and release plan](../../../OrdeloAgent/plans/ordelo-wa-conversation/technical-implementation.md) to align the peer image, SQL contracts, backend, storefront and payment configuration. Record the actual revisions and approved disable/restore controls in the [release manifest](../../../OrdeloAgent/plans/ordelo-wa-conversation/release-readiness.md#revision-manifest-and-preflight).

The peer maintainer records the selected model, scoped credential reference and measured runtime limits. The storefront owner records the authorized discovery origin, credential and contract. The release lead sets and verifies greeting, follow-up and fallback thresholds and zero scope violations. Use the [proposed starting values in master §1](../../../OrdeloAgent/plans/ordelo-wa-conversation/technical-implementation.md#1-extend-the-existing-peer-entrypoint). Missing model-only settings degrade conversation while fixed shopping, STOP and ticket workers remain available.

The coordinated release enables signed `profile.return.issue` and `profile.return.challenge.claim` for guest saved details. Membership work is limited to the provider-neutral schema, verified-principal and authorization contracts, and offline checks. The candidate has no member issuer, email/SMTP dependency, member traffic, buyer cookies or history collection. Keep `member.challenge.claim` off the dispatcher and deny it even with a valid signature. [G7 boundary](../../../OrdeloAgent/plans/ordelo-wa-conversation/release-readiness.md#membership-preparation-and-g7)
