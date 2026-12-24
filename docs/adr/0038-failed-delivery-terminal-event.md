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
   cancellation nor a refund. Only operations can record it; a rider's request, a customer's complaint or a Support
   Case cannot.
2. Completion and failure compete for one terminal transition, guarded on the dispatch row in the database. The first
   one wins and the other changes nothing. Delivered or failed notices are sent only after the winning transition is
   committed.
3. OrdeloAgent owns the terminal state (dispatch, summary, in-flight row, rider thread, pending reminders) and posts a
   `delivery-failed` event to the restaurant app (`POST /rider-event-hooks/{rest_ref}/delivery-failed`), carrying the
   same delivery-summary payload as `delivery-timedout` plus the reason. The failure is stored as a durable work item, and
   OrdeloAgent repeats the post until the app confirms that the thread no longer holds the order. Web orders are never
   posted to a restaurant app.
4. The runtime checks the event against the recorded failure and the exact order and thread, then releases the retained
   specialist and clears order-scoped state before it answers. After that it runs the graph with a system cue so the
   model tells the customer the delivery was closed. It says support has their case only when a case was recorded, and
   never mentions or promises a refund outcome. The notice is sent at most once; a missed one is raised with Overwatch.
5. Before the outcome is recorded, a customer's refusal or complaint is an Escalation with category
   `refused_delivery` (ADR-0036).

## Consequences

- A new HTTP contract between OrdeloAgent and every Restaurant Application; both sides ship in one release window.
- Every reader of delivery status, including the order page, the Ordelo chat and the audited phone reveal, must know the
  failed state before operations can record one.
- Rider pay for a Failed Delivery stays manual with Overwatch.
- The rider-side terminal state is designed and tested in OrdeloAgent, not here.
- Capturing the card at rider acceptance is unchanged, so a Failed Delivery usually needs a manual refund.

## References

- Plan: [elas-move-and-delivery-support.md](https://github.com/Byteloop-AI-Limited/restaurant-agents/blob/10450366f7b4ce08ca6a55055f0b8ab1c1f2de6c/plans/elas-move-and-delivery-support.md)
- `packages/restaurant-agent-runtime/src/restaurant_agent_runtime/watomation/routers/rider_event_hooks.py`
- `packages/restaurant-agent-runtime/src/restaurant_agent_runtime/rest_agent/specialist_lifecycle.py`
- OrdeloAgent `ordelo/job_exit.py`, `watomation/routers/delivery_hooks.py`
