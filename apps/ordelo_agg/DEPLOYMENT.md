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

Point the Ordelo number's webhook away from this app. Roll back with `fly deploy` of the previous image.
Nothing in the restaurant apps or OrdeloAgent depends on this app.
