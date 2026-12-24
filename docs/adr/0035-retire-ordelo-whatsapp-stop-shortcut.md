# ADR-0035: Retire the Ordelo WhatsApp STOP shortcut

- Status: Accepted
- Date: 2026-12-15
- Decision owners: Restaurant platform owner and maintainers
- Supersedes in part: [ADR-0028](0028-ordelo-whatsapp-marketing-consent.md) (point 5, the STOP shortcut and its
  compatibility keywords) and [ADR-0029](0029-ordelo-peer-conversation-follows-sfcs-agent-pattern.md)
  (point 5, STOP via a Yes/No card, and the STOP line in the welcome and receipts)

## Context

Every customer-facing Ordelo WhatsApp surface advertised "Reply STOP": the welcome, menu notes, receipts,
progress updates, the private order link and the storefront checkout and order-status copy. STOP then sent a
Yes/No card, and the order-only and all-messages scopes shared one keyword. Customers who wanted only to stop
offers could end their order updates, and the generic card added a second step to a request that should take
effect at once. The WhatsApp Business policy and the ICO treat service messages and marketing separately, and
withdrawing marketing consent must be as easy as giving it.

## Decision

1. Customer-facing copy no longer mentions STOP, and the peer issues no new STOP Yes/No cards or STOP retry
   buttons. An outbound guard (`send.drop_stop_instructions`) strips any "reply STOP" sentence, including one
   the model copies from old thread history.
2. Withdrawal is routed by intent, deterministically and without the model for clear requests:
   - Marketing ("no more offers") calls the new `ordelo_wa_marketing_withdraw`. It suppresses Ordelo marketing
     and invalidates the pending marketing prompt, with the sender lock and suppression record of dual STOP.
     Order subscriptions, receipts and tracking continue.
   - "Stop updates" and "unsubscribe from updates" call `ordelo_wa_stop` directly. It is order-only, with its existing side
     effects, including expiry of private order-page grants. A narrower notification preference is deferred.
   - "Stop all messages" calls `ordelo_wa_dual_stop` directly.
   - Bare STOP or a bare "unsubscribe" gets a plain-language question about which messages to stop, and no write.
     A short whole-message answer straight after it ("offers", "updates", "all") acts without the model.
   - Paraphrases of a marketing request reach the model tool `withdraw_marketing`.
3. An acknowledgement is sent only after the write succeeds. A failed write gets a polite reply with no
   acknowledgement and no retry button.
4. Already-issued `confirm_stop` cards are still accepted with their original scope, context, expiry and
   one-use validation. Remove that callback and the `runner.py` `pending_stop` guard after 24 hours and the
   rollback window.

## Consequences

- Apply `ordelo_wa_marketing_withdraw` (OrdeloAgent `notifications/ordelo_wa_consent.sql`) before the peer
  deploys. Release order: SQL, then peer, then storefront.
- The previous peer image still has a working STOP route, so rollback needs no SQL change. Keep all consent RPCs
  and suppression records, and roll application builds back independently of consent data.
- Public hold (ADR-0032) intercepts inbound withdrawals while outbound order-event wakes continue. Check
  withdrawal with the hold on.
- Order-only withdrawal still ends the subscription. A delivery preference for proactive notifications (plan
  step 2.2) remains to do.

## References

- [Retire-STOP plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/ordelo-wa-conversation/retire-stop-plan.md)
- [Peer deployment guide](../../apps/ordelo_agg/DEPLOYMENT.md)
- [Withdrawal tests](../../apps/ordelo_agg/tests/test_stop_withdrawal.py)
- [Consent SQL](../../../OrdeloAgent/ordelo_datamodels/notifications/ordelo_wa_consent.sql)
