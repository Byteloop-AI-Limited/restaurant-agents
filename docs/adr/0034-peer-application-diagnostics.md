# ADR-0034: Peer application diagnostics

- Status: Accepted
- Date: 2026-12-15
- Decision owner: Restaurant platform owner
- Amends: [ADR-0026](0026-ordelo-whatsapp-peer-application.md), decision 2

## Context

Operators need to inspect a saved Ordelo WhatsApp conversation by thread ID,
including after the conversation closes. The WhatsApp `/debug` command only
looks up the sender's active thread. The rider and restaurant services refuse
the `ORDELO_WA` namespace because the peer application owns those checkpoints.

## Decision

Remove the blanket prohibition on peer debug and human-in-the-loop routes.
Peer applications may provide their own diagnostic routes for their own data
under the existing isolation rules.

The Ordelo WhatsApp app provides a read-only `GET /thread-hooks/debug-state-by-thread`
route in local Swagger. It accepts direct loopback requests and checks the
canonical thread ID and the stored `ORDELO_WA` owner before reading the saved graph state.
It accepts active and closed threads and returns private state with `Cache-Control: no-store`.

## Consequences

The peer can expose its own diagnostics without registering the restaurant
debug router or depending on another application. Operators can inspect saved
threads on the machine running the local app. The rider and restaurant routes
keep their existing namespace checks.

See the [constitution](../../CONSTITUTION.md#peer-applications),
[route implementation](../../apps/ordelo_agg/src/ordelo_wa_agent/app.py), and
[Swagger instructions](../../apps/ordelo_agg/DEPLOYMENT.md#inspect-a-saved-whatsapp-thread).
