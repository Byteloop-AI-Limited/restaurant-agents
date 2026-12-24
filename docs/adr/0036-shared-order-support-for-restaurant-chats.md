# ADR-0036: Restaurant chats share the order-support module with restaurant-order authorisation

- Status: Accepted
- Date: 2026-12-20
- Decision owners: Restaurant platform owner and maintainers
- Related: [ADR-0018](0018-retained-specialist-lifecycle-and-service-selection.md) (retained specialist),
  [ADR-0017](0017-ordelo-owned-feedback-admin-notifications.md) (Restaurant Feedback),
  [ADR-0026](0026-ordelo-whatsapp-peer-application.md) (peer application)

## Context

Incident ELAS-BCFR-20 (20 Dec 2026): during a retained delivery the customer asked to cancel and refund, and gave the
rider floor and entry details. The standard delivery agent had no tool for either. `transfer_to_triage` is
blocked while `retain_thread=True` (ADR-0018), and `submit_restaurant_feedback` is triage-only, so the agent promised to
escalate and could not. The rider never received the notes.

The peer application `apps/ordelo_agg` already solves both: `escalate_to_overwatch` (11 categories, a de-duplicated
Support Case and a ticketed Overwatch alert) and `update_delivery_instructions` (a Delivery-Instruction Update that
reaches the rider). Its OrdeloAgent RPCs (`ordelo_wa_support_raise`, `rider_instruction_save`) authorise only a sender
holding an active ORDELO_WA chat subscription for the order, so a restaurant customer would get `no_access`. An app
must never import another app package (constitution), so the restaurant apps cannot reuse the peer's module as it is.

## Decision

1. Order support (Escalation and Delivery-Instruction Update) is one runtime module in `restaurant-agent-runtime`,
   used by both the peer and every Restaurant Application. Its interface takes an authorisation adapter and returns
   finite outcomes; it never cancels, refunds or changes an order.
2. Two adapters sit at that seam: the chat-subscription adapter (ORDELO_WA, the existing RPCs) and the
   restaurant-order adapter (new OrdeloAgent RPCs `restaurant_support_raise` and `restaurant_rider_instruction_save`,
   which authorise against the persisted order: its customer is the inbound sender, and its brand, taken from the
   order number, is one of the brands the app serves). Both RPC families call the same internal case and instruction logic in OrdeloAgent.
3. The runtime passes the brands the app serves (the identity's `rest_ref`, plus the `RestaurantSelection` choices for
   a multi-restaurant app such as ELAS with CHKS). `AgentState.rest_ref` is the app identity and `selected_rest_ref` is
   a browsing choice; neither authorises an order. The WhatsApp id comes from the inbound message and the order number
   from the retained order. The model supplies only the category, summary or note text. A CHKS order stays CHKS for
   authorisation, while webhooks for it route to the ELAS app.
4. The tools sit on the standard delivery agent for SFCS, BNAT and ELAS, available while retained, and ship in one
   coordinated release. The retained-specialist guard on handoffs is unchanged.
5. During a retained delivery, a problem with the current order is an Escalation (to Overwatch) only. Restaurant
   Feedback stays on triage for praise, suggestions and problems raised after the order.
6. Escalation adds the category `refused_delivery`. The agent writes every reply from the tool result; it never
   promises a cancellation, refund or reply time.

## Consequences

- Escalation is no longer specific to the Ordelo WhatsApp chat (glossary updated).
- The restaurant runtime gains a direct RPC dependency on OrdeloAgent for these two actions, alongside its existing
  HTTP hooks. The SQL must be applied before the runtime code ships.
- `ordelo_agg`'s pure support-tool tests move to the runtime; its subscription and graph tests stay in the app.
- Overwatch, not the restaurant, decides whether to involve the restaurant for an escalated order problem.
- The pre-model refund-timing reply of ADR-0018 answers any message that mentions a refund without running the
  model, so it would stop a refund request from ever reaching Escalation. The owner approved replacing it on
  21 Dec 2026 (plan decision D11). Refunds are manual, so no agent looks up or reports refund status. The model raises a
  `refund_request` Escalation and, once the case is confirmed, tells the customer that the customer service team has been
  notified and will be in touch. The same rule covers the order page and the Ordelo chat, which stop showing
  `refunded`. ADR-0018 is amended when this ships.
- Rider location stays on WaLocation (ADR-0019) for restaurant apps; unifying it with the peer's ticketed pin is a
  separate decision.

## References

- Plan: [elas-move-and-delivery-support.md](https://github.com/Byteloop-AI-Limited/restaurant-agents/blob/10450366f7b4ce08ca6a55055f0b8ab1c1f2de6c/plans/elas-move-and-delivery-support.md)
- `apps/ordelo_agg/src/ordelo_wa_agent/support_tools.py`, `graph.py` (escalation and instruction prompt rules)
- `packages/restaurant-agent-runtime/src/restaurant_agent_runtime/rest_agent/agents/delivery.py` (delivery tools)
- OrdeloAgent `ordelo_datamodels/notifications/ordelo_wa_support_case.sql`,
  `ordelo_datamodels/ordering/rider_instruction_update.sql`
