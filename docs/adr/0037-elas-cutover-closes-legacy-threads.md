# ADR-0037: ELAS cutover closes legacy threads

- Status: Accepted
- Date: 2026-12-20
- Decision owners: Restaurant platform owner and maintainers
- Amends: [ADR-0020](0020-app-owned-restaurant-selection.md), the cutover consequence that in-flight `elai` threads
  continue in the new app and are asked to choose a restaurant once

## Context

ADR-0020 assumed that after `ELAS_APP_URL` moves from the legacy `elai` deployment to `apps/elas`, a customer's open
thread simply continues and lacks only `selected_rest_ref`. Both apps share the same `thread` table (keyed by agent
`ELAS` and recipient) and the same LangGraph checkpoint tables. The new app would therefore load checkpoints written by
a different graph (different node names, state keys and pending tasks). No checkpoint-compatibility test exists, and the
failure mode is a broken first turn for a real customer.

## Decision

1. The owner chooses the switch time and performs the switch manually, only after the new app passes the plan's
   testing gates.
2. Immediately before the switch, new messages and order starts are held back, and the owner checks that neither brand
   (ELAS or CHKS) has an order in progress: no delivery short of completed or failed, no takeaway not yet collected, no
   paid order awaiting the restaurant, and no unpaid checkout or pending hook that could still reopen the old flow.
3. At the switch, every open `ELAS` thread is closed (`is_active = false`). Each customer's next message starts a new
   thread on the new graph. Saved customer details live in `customer_master` and are unaffected.
4. Legacy `elai` stays deployed without traffic for 48 hours as the rollback path. Rolling back has the same problem in
   reverse, because `elai` would load checkpoints written by the new graph. So a rollback also holds messages back,
   drains in-flight orders, closes the open threads created by the new app, restores `ELAS_APP_URL`, the AWS callback
   setting and the Meta callback, verifies the effective routing, and only then lets messages in.

5. ELAS has one WhatsApp account, the live one, so the live test before the cutover uses it with the callback pointed at
   a local app (owner, 21 Dec 2026). That run follows steps 2 to 4 in both directions: drain and close threads before
   it starts, then drain, close and restore when it ends.

## Consequences

- Customers lose prior chat context only; in a quiet window this is at most a greeting or a half-browsed menu.
- No checkpoint migration or compatibility layer is built.
- The cutover procedure in `docs/onboarding-new-fly-app.md` §7 and `apps/elas/DEPLOYMENT.md` gains the
  drain check and the thread-closing step.

## References

- Cutover runbook: [elas-move-and-delivery-support.md](https://github.com/Byteloop-AI-Limited/restaurant-agents/blob/10450366f7b4ce08ca6a55055f0b8ab1c1f2de6c/plans/elas-move-and-delivery-support.md)
- `packages/restaurant-agent-runtime/src/restaurant_agent_runtime/services/thread_management/thread_handler.py`
- `elai/services/thread_management/` (legacy thread handler, same table)
