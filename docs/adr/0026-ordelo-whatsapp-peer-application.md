# ADR-0026: Ordelo WhatsApp Peer Application

- Status: Accepted
- Amended by: [ADR-0029](0029-ordelo-peer-conversation-follows-sfcs-agent-pattern.md) (the peer may reuse shared `rest_agent` primitives)
- Amended by: [ADR-0034](0034-peer-application-diagnostics.md) (peer applications may provide their own diagnostic routes)
- Date: 2026-12-06
- Decision owners: Restaurant platform owner and maintainers

## Context

Ordelo needs its own customer WhatsApp number where people can start an order
for any onboarded restaurant through the Ordelo web storefront (the "Ordelo
WhatsApp aggregator", app key `ORDELO_WA`; plan in OrdeloAgent
`docs/ordelo-wa-decisions.md`). The owner placed it in this repository
(decision D4) as a distinct customer flow.

The constitution described only Restaurant Applications. Each one has a
`RestaurantIdentity`, is assembled by `create_restaurant_app`, owns
restaurant-prefixed routes, and bootstraps restaurant customers, payment and
the standard graph. `ORDELO_WA` is not a restaurant: it has no
`restaurant_master` row, no menu, no kitchen and no `rest_ref`; nine
characters do not fit `restaurant_master.rest_ref varchar(4)`. Building it
with the restaurant factory would make it look like a tenant to every
restaurant-scoped path (routes, stale-thread jobs, URL lookups, cache reset).

The callback is unsigned (ADR-0022). Any sender, text or message id it
receives is a claim, not an identity.

## Decision

1. The constitution gains a **Peer Applications** category. A Peer
   Application lives under `apps/<name>`, is a workspace member with its own
   distribution, entrypoint, Fly manifest and tests, and keeps every
   isolation invariant of a Restaurant Application: one requested WABA
   namespace with no fallback, one server-bound WhatsApp client passed
   explicitly, one worker, no module-global clients, no import of any other
   application package.
2. A Peer Application has **no `RestaurantIdentity`** and must not call
   `create_restaurant_app`, construct a `RestaurantRuntime`, an Operational
   Lookup Cache, a `GraphAdapter`, or register restaurant handlers, rider or
   admin flows, debug/HIL routes or restaurant-prefixed routes. It composes
   its own small runtime from shared primitives (`WabaBusinessSettings`, PyWa,
   LangGraph where needed).
3. The first Peer Application is `apps/ordelo_agg` (distribution
   `ordelo-wa-agent`, module `ordelo_wa_agent.main:app`, WABA namespace
   `ordelo_wa`, thread namespace and app key `ORDELO_WA`).
4. Restaurant runtimes refuse the peer namespace. Thread ids beginning
   `ORDELO_WA-` are rejected with `404` by the restaurant debug and HIL routes
   before any graph call; restaurant URL lookups and cache reset do not admit
   `ORDELO_WA` as an application reference.
5. The peer treats unsigned inbound content as claims. Starting an order needs
   no proof (owner decision, 6 December 2026): a shopping message gets a plain
   storefront town link that carries nothing about the sender, and the peer
   makes no backend call for it. Any later customer-specific effect (saved
   details, order updates, invitations) goes through OrdeloAgent's internally
   authenticated peer command interface (signed per request, exact audience,
   operation and inbox scope, nonce and idempotency key), with ownership checked
   at that step. Invitation secrets reach only deterministic sends, never a
   model, graph state, thread history or logs.

## Consequences

- Restaurant releases are unaffected by the peer except for the shared
  `thread_hooks` fence (decision 4), which is a shared-runtime change and
  ships to SFCS, BNAT and ELAS in one coordinated release.
- The peer is deployed and rolled back on its own (`APP_PACKAGE=ordelo-wa-agent`).
  It is not in the Project Cache Reset target set or restaurant diagnostics.
- Import-boundary tests cover the peer: it must import no application package
  and no restaurant factory.
- A future second Peer Application follows the same rules and needs its own ADR.

## References

- [CONSTITUTION.md, Peer applications](../../CONSTITUTION.md#peer-applications)
- [ADR-0003](0003-one-isolated-runtime-and-whatsapp-client-per-application.md)
- [ADR-0022](0022-disable-webhook-signature-validation.md)
- OrdeloAgent [technical implementation](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/archive/ordelo-whatsapp-aggregator/technical-implementation.md)
