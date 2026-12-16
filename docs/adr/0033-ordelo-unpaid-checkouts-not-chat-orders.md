# ADR-0033: Unpaid checkouts are not chat orders

- Status: Accepted
- Date: 2026-12-14
- Decision owners: Restaurant platform owner and maintainers
- Supersedes in part: [ADR-0030](0030-ordelo-one-order-in-progress-per-chat.md)

## Context

Unpaid checkout drafts have retained conversations and blocked menu links, even
though a customer has not placed an order. Payment can arrive after the chat
has closed, and must start a useful conversation rather than a silent thread.

## Decision

An unpaid checkout is not a chat order: it does not retain or create a chat,
block a menu link, appear in status results, or get raised by the agent. An
unpaid event may be recorded silently in an already active thread. Only paid,
non-terminal orders retain the chat and trigger ADR-0030's order-in-progress
block. OrdeloAgent owns the event claim and status filtering.

Payment after closure starts a new chat with a payment receipt followed by one
brief agent confirmation, greeting by the earlier WhatsApp name if available,
then the checkout name if not. The agent sees only the receipt's authorised
fields; proof-gated information remains governed by ADR-0027. Subsequent
customer messages resume that thread normally.

Checkout activity receives a configurable inactivity grace period (default 15 minutes),
subject to the accept window for unpaid order activity and the existing 24-hour cap.
OrdeloAgent and the peer's stale recheck share the close-due predicate. Grace is
an experience improvement, not the correctness boundary.

Check status goes through the model, forced to call `order_status` first. It
offers the menu for no orders, status for one, or per-order choices for several;
a deterministic runner fallback handles a model that sends nothing.

## Consequences

The SQL claim change must be applied before the peer release. Free-form
WhatsApp sends may be refused outside the 24-hour window; failures are logged,
and template fallback remains future work. Existing unpaid checkout drafts may
remain in checkpoints but must not be treated as open orders. Old checkpoints already retained by an unpaid order release only at the 24-hour cap.

## Implementation and verification (14 Dec 2026)

The SQL was applied live at about 18:05 UTC; the updated peer was verified locally,
but the Fly peer still runs old code and needs deployment. Changes are uncommitted
in both repositories. A live Check status button tap and the revised greeting
wording still need verification; basket-key restoration and a WhatsApp template
fallback remain follow-ups. See the [plan](../../../OrdeloAgent/plans/2026-12-14-ordelo-wa-unpaid-checkout-and-inactivity.md)
and [run report](../../../OrdeloAgent/docs/releases/verify-test-order-local-setup-2026-12-14-ordelo-wa-unpaid-checkout.md).

## References

- `apps/ordelo_agg/src/ordelo_wa_agent/graph.py`, `progress.py`, `runner.py`
- OrdeloAgent `ordelo_datamodels/notifications/ordelo_wa_progress.sql`
- [ADR-0027](0027-ordelo-whatsapp-proved-order-access.md)
