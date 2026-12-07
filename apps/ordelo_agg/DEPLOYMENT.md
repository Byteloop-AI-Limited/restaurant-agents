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

## Run locally

```bash
scripts/run-agent.sh --app ordelo_agg   # port 3101; use another port if a restaurant app is running
```

## Disable and roll back

Full runbook (stop sends, rollback, open work, known limits, worker fencing, retention): OrdeloAgent
`docs/ordelo-wa-operations.md`.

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
