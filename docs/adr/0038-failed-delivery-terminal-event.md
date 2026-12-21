# ADR-0038: Failed Delivery is a terminal fulfilment event

- Status: Accepted
- Date: 2026-12-20
- Decision owners: Restaurant platform owner and maintainers
- Extends: [ADR-0018](0018-retained-specialist-lifecycle-and-service-selection.md) (terminal events release the
  retained specialist)

## Context

In incident ELAS-BCFR-20 the rider picked up the food, could not find the flat, and the customer refused the cold
food. OrdeloAgent only alerted operations: the dispatch stayed `pickedup`, the rider kept getting delivery reminders,
and the customer's retained delivery flow never ended. The owner classified this as a new delivery scenario.
Refunds stay manual, by operations; no agent refunds or promises one, and nothing authorises one automatically.

## Decision

1. A Failed Delivery is a delivery that ended after pickup without reaching the customer. Operations record it in
   OrdeloAgent with a reason; the first reason is `refused_by_customer`. It is terminal and is neither a
   cancellation nor a refund.
2. OrdeloAgent owns the terminal state (dispatch, summary, in-flight row, rider thread, pending reminders) and posts a
   `delivery-failed` event to the restaurant app (`POST /rider-event-hooks/{rest_ref}/delivery-failed`), carrying the
   same delivery-summary payload as `delivery-timedout` plus the reason.
3. The runtime treats it like the other terminal fulfilment events (ADR-0018): it releases the retained specialist,
   clears order-scoped state, and runs the graph with a system cue so the model tells the customer the delivery was
   closed and that support has their case. The model does not mention or promise a refund outcome.
4. Before the outcome is recorded, a customer's refusal or complaint is an Escalation with category
   `refused_delivery` (ADR-0036).

## Consequences

- A new HTTP contract between OrdeloAgent and every Restaurant Application; both sides ship in one release window.
- The rider-side terminal state is designed and tested in OrdeloAgent, not here.
- Capturing the card at rider acceptance is unchanged, so a Failed Delivery usually needs a manual refund.

## References

- `plans/elas-move-and-delivery-support.md`
- `packages/restaurant-agent-runtime/src/restaurant_agent_runtime/watomation/routers/rider_event_hooks.py`
- `packages/restaurant-agent-runtime/src/restaurant_agent_runtime/rest_agent/specialist_lifecycle.py`
- OrdeloAgent `ordelo/job_exit.py`, `watomation/routers/delivery_hooks.py`
