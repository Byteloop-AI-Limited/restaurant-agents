# ADR-0032 · Ordelo WhatsApp public hold

- Status: Accepted
- Date: 2026-12-10
- Decision owners: Restaurant platform owner and maintainers

## Context

Ordelo is advertising its WhatsApp number before the 16 December launch.
Public visitors need a welcome and a way to browse restaurants and see the
savings in Orpington. Overwatch needs access to the conversation for testing.

## Decision

The peer registers higher-priority PyWA handlers for messages, button taps,
and list selections. An async filter checks the existing Overwatch list.
A matched update goes through the same inbox validation and message ID
deduplication as a conversation update, then sends the welcome
without allocating a thread or calling the model. The reply includes the
public **Open menu** link to `/town/orpington?via=wa` when the storefront
base is available. A sender can get one welcome per ten minutes per process.

The peer registers the hold handlers only when its process environment sets
`ORDELO_WA_HOLD=on`. The pre-launch Fly manifest sets it to `on`. Setting it to
`off` and starting the peer opens public conversations. The hold stays
available for reuse with copy appropriate to the next event.

## Consequences

- If the Overwatch list is unavailable, any sender can receive the welcome.
- The guard covers inbound STOP and Check status while enabled. Keep public
  WhatsApp order updates closed during this period. Outbound wakes and message
  statuses have their own handlers.
- A missing or invalid storefront base results in a text-only welcome.

## References

- [PyWA handler registration](../../apps/ordelo_agg/src/ordelo_wa_agent/app.py)
- [Guard and reply](../../apps/ordelo_agg/src/ordelo_wa_agent/hold.py)
- [Deployment runbook](../../apps/ordelo_agg/DEPLOYMENT.md#whatsapp-public-hold)
