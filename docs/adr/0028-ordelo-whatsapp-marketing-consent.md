# ADR-0028: Ordelo WhatsApp marketing consent and STOP

- Status: Accepted
- Partly superseded by: [ADR-0029](0029-ordelo-peer-conversation-follows-sfcs-agent-pattern.md) (STOP via a Yes/No card; idle close via the stale-thread job)
- Date: 2026-12-07
- Note (15 December 2026): the STOP provisions (point 5 and the compatibility keywords) are superseded by [ADR-0035](0035-retire-ordelo-whatsapp-stop-shortcut.md).
- Decision owners: Restaurant platform owner and maintainers

## Context

SFCS and BNAT's standard consent flow serializes `CallbackButtonData` into
native PyWa Yes and No reply buttons. Both apps pass the payload class through
`AgentBindings`. The shared factory binds it to a PyWa `CallbackButtonHandler`
with a `/SelectConsent` substring filter. The handler writes consent for the
runtime's restaurant through OrdeloAgent and resumes the graph by recipient.
It does not authorize the reply against the original prompt or require an
exact Yes or No. The existing table is keyed to a customer and a restaurant.
The Ordelo peer has no restaurant identity or marketing callback today. Its
current STOP path stops only order-progress subscriptions.

## Decision

1. Supersede [ADR-0026](0026-ordelo-whatsapp-peer-application.md#decision)
   decision 5's signed peer-command requirement only for the Ordelo
   marketing choice and withdrawal operations and the associated dual STOP.
   Use scoped database operations owned by OrdeloAgent. Keep the
   [ADR-0027](0027-ordelo-whatsapp-proved-order-access.md#decision) exception
   limited to proved order access. All Peer Application composition and
   isolation rules in ADR-0026 remain in force.
2. Store the Ordelo-brand choice and STOP suppression in a private
   Ordelo-specific consent table keyed by the exact accepted 7–15 digit
   sender in the Ordelo inbox scope. Keep restaurant consent and customer
   master tables, keys and grants intact. No restaurant choice, order,
   subscription or order-page proof grants Ordelo marketing consent.
3. Use the existing `CallbackButtonData` serialization pattern with a
   strict peer-owned payload and native selectable PyWa Yes and No
   `Button` replies. Bind the payload and consent handler to the same
   server-bound Ordelo client. A dedicated `CallbackButtonHandler` on the
   existing PyWa webhook selects the exact peer action and version, then
   validates a literal `yes` or `no` and rejects malformed or unexpected
   fields. Authorize a choice only against the server-issued, current,
   unexpired and unused prompt and its exact action, issuing active peer
   session, inbox, sender, generation and original message context.
   Reject missing or mismatched required context. An unsigned sender claim,
   context alone or the currently active thread found by phone provides
   no prompt authority.
4. In one transaction, consume the prompt actions, record the explicit
   choice and apply the deterministic close to the exact issuing session.
   Recheck idle eligibility, the current generation and absence of a live
   hold for an idle-issued card. Acknowledge only after commit. A replay,
   stale button or superseded session cannot write a choice or create,
   resume or close a successor. No changes only Ordelo marketing. It
   leaves order progress and order access intact. An unanswered card
   records no choice. Use the restaurant's 30-day re-ask baseline from a
   committed ordinary No. Keep any unanswered-attempt cooldown separate.
5. Bare STOP needs no confirmation. In one scoped, idempotent transaction
   durably suppress Ordelo marketing, invalidate outstanding consent
   actions and stop current Ordelo order-progress subscriptions for that
   sender. Serialize STOP with choice commits so STOP overrides a
   previously committed Yes and a pre-STOP button cannot restore consent.
   Re-delivery of the same STOP must not undo a later deliberate action.
   Keep STOP suppression distinct from a dated No, with no automatic
   expiry or re-ask. Preserve the current order-only scope of
   `unsubscribe`, `stop updates` and `cancel updates` as the compatibility
   mapping. The operation affects neither restaurant preferences nor
   fulfilment.

## Consequences

- Keep the menu URL button and consent reply buttons separate. The model has
  no authority over choice, withdrawal, recipient or session selection.
- Scope and serialize the database writes and ticket claims so stopped
  bindings cannot claim later sends. A provider attempt already in flight
  cannot be recalled. The buyer's original page grant stays independent.
- Use the checked-in SFCS and BNAT wire flow as the parity reference.
  Verify selectable-button serialization and actual PyWa dispatch with
  offline fixtures, including invalid context, STOP versus stale Yes,
  replay after restart and rollback between the two STOP writes.

## References

- [Peer Application constitution](../../CONSTITUTION.md#peer-applications)
- [Shared callback data class](../../packages/restaurant-agent-runtime/src/restaurant_agent_runtime/rest_agent/agent_wa_senders.py#L14)
- [Yes and No button emission](../../packages/restaurant-agent-runtime/src/restaurant_agent_runtime/rest_agent/agent_wa_senders.py#L121)
- [SFCS binding](../../apps/sfcs/src/sfcs_agent/main.py#L39) and [BNAT binding](../../apps/bnat/src/bnat_agent/main.py#L17)
- [Bound consent handler](../../packages/restaurant-agent-runtime/src/restaurant_agent_runtime/web/app_factory.py#L159) and [PyWa registration](../../packages/restaurant-agent-runtime/src/restaurant_agent_runtime/web/app_factory.py#L238)
- [Restaurant consent write and graph resume](../../packages/restaurant-agent-runtime/src/restaurant_agent_runtime/watomation/on_callback_handler.py#L399)
- [Restaurant consent HTTP client](../../packages/restaurant-agent-runtime/src/restaurant_agent_runtime/services/ordelo_service/ordelo_service.py#L103) and [customer-hook upsert](../../../OrdeloAgent/watomation/routers/customer_hooks.py#L137)
- [Existing PyWa button webhook fixture](../../apps/sfcs/tests/test_offline_reply.py#L72)
- [Current peer handler registration](../../apps/ordelo_agg/src/ordelo_wa_agent/app.py#L37) and [current STOP classifier](../../apps/ordelo_agg/src/ordelo_wa_agent/intent.py#L13)
  - Note (7 December 2026): `intent.py` was removed by [ADR-0029](0029-ordelo-peer-conversation-follows-sfcs-agent-pattern.md); STOP now reaches the agent graph (`graph.py`), which sends a Yes/No card.
- [Existing restaurant re-ask predicate](../../packages/restaurant-agent-runtime/src/restaurant_agent_runtime/services/ordelo_service/datamodels/cust_rest_map_pymodel.py#L100)
- [Restaurant consent schema](../../../OrdeloAgent/ordelo_datamodels/core/cust_rest_map.sql#L35) and [current order-only STOP SQL](../../../OrdeloAgent/ordelo_datamodels/notifications/ordelo_wa_progress.sql#L253)
- [Ordelo marketing consent plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/ordelo-wa-conversation/marketing-consent.md)
