# ADR-0027: Ordelo WhatsApp proved order access

- Status: Accepted
- Partly superseded by: [ADR-0029](0029-ordelo-peer-conversation-follows-sfcs-agent-pattern.md) (chat secrets in `AgentState`)
- Date: 2026-12-07
- Decision owners: Restaurant platform owner and maintainers

## Context

[ADR-0026](0026-ordelo-whatsapp-peer-application.md#decision) requires signed
peer commands for later customer-specific effects. The current linked-order
details flow instead uses an order-page grant, an order-specific chat code
check, scoped database RPCs and an opaque wake ticket. OrdeloAgent verifies
the full page grant and the code entered on that page. The Peer Application
claims the ticket through the database and sends to the stored subscription
destination. Successful proof currently unlocks a limited summary of items,
total and restaurant contact. The checked-in signed peer-command module is
unwired.

The owner approved extending the current proof and ticket flow to release a
full Order page link and a separate delivery handover code when the delivery
is eligible. Reusing that flow keeps authorization with the order and its
active linked chat and avoids adding a second command transport for these two
releases.

## Decision

1. Supersede ADR-0026 decision 5's signed peer-command requirement only for
   the order-page proof and deterministic release of these two values.
   Extend OrdeloAgent's existing proof and opaque ticket RPC flow. Require
   a valid full page grant and fresh proof for the expanded purpose, tied to
   the exact web order and its active subscription. An unsigned inbound
   sender claim, order reference, invitation, saved-details check or prior
   summary unlock provides no authority for either release.
2. Make the same proof available for any actively linked web order,
   including an ordinary web order linked later by invitation and a
   terminal order whose binding remains active. A successful check permits
   a full Order page link scoped to that order and linked to the proof. Keep
   the buyer's existing grant independent. The separate handover message
   requires live delivery eligibility at claim, including the current
   assignment and an available code. Check eligibility whether proof or
   assignment commits first. Retain the scope of existing summary access.
3. Recheck current proof and subscription authority at claim. An opaque
   ticket identifies work, and claim supplies the trusted destination.
   For chat delivery, send only through the Peer Application's bound
   Ordelo WhatsApp client. Use atomic claims to prevent duplicate
   attempts. Keep the link, code and proof out of ordinary progress,
   model input and output, checkpoints, persisted agent conversation
   history and logs. STOP, expiry and rebinding must prevent pending
   releases under the old binding. Carry proof and binding lineage into
   verification of the chat-issued full grant.
4. Keep ADR-0026's Peer Application composition and isolation in force.
   The peer owns its graph, prompt and orchestration choices within the
   constitution, including use of LangGraph. The graph gains no authority
   over proof, grants, destinations or private sends. The peer retains its
   own WABA namespace and one bound client and worker. Restaurant factories,
   identities, graph adapters, routes and diagnostic paths remain outside
   peer composition. Restaurant customer senders provide no fallback.

## Proposed amendment (8 December 2026): payment receipt in the chat

Status: **Proposed.** It becomes Accepted when phase P2 (the agent runs on order events; OrdeloAgent `docs/adr/0020-order-progress-is-one-projection-woken-by-a-database-signal.md`) is live-checked.

When a linked web order is paid, the chat receives a payment receipt without the order-page proof, in two cases:

- the order was checked out from the chat's own ordering link (`?via=wa`);
- the chat was linked by an invitation made from a recovered or full grant.

The receipt lists the items with modifiers, the fees and the total. Invitations made from a status-only grant get a summary receipt: order number, restaurant, mode, status and Track order. The receipt never carries the address, notes, the handover code or the `/o/` link. Those remain proof-gated releases under decision 3.

## Amendment (17 December 2026): per-order code sharing

For a chat-originated checkout, release the delivery handover code only when
that order's buyer explicitly opted to share it with the originating chat.
Invitation-linked chats retain the live full-page-proof requirement. OrdeloAgent
checks the active binding and current dispatch at claim; a pending assignment
update takes priority over a late proof claim. A code is claimed at most once
per dispatch. Provider failures are unconfirmed and are not replayed.

How the peer sends the code was changed later the same day: both the assignment
update and a late proof release are agent event runs that put the code in the
model's history, so the agent can repeat it when asked (ADR-0029 amendment
"the agent sees the delivery code"). The code is no longer kept as a private
detail.

## Consequences

- Checkout entry and invitation redemption keep their separate
  subscription behavior. Proof adds order access for the linked chat and
  leaves order origin, attribution and ordinary progress routing intact.
- Implementation must distinguish proof success, claim and provider
  outcome. It must cover both binding sources, proof before and after
  assignment, live terminal bindings, STOP and rebinding, and replay.
- Grant lifetime and the exact persistence, RPC and response contracts
  remain implementation design choices. This decision grants no authority
  for marketing consent, saved details or unrelated peer commands.

## References

- [Constitution, Peer applications](../../CONSTITUTION.md#peer-applications)
- [Unsigned webhook decision](0022-disable-webhook-signature-validation.md)
- [Existing proof routes](../../../OrdeloAgent/watomation/routers/web_hooks.py#L271)
- [Existing order-page proof orchestration](../../../OrdeloAgent/utils_common/ordelo_wa/progress.py#L114)
- [Existing proof and ticket SQL](../../../OrdeloAgent/ordelo_datamodels/notifications/ordelo_wa_progress.sql#L343)
- [Existing peer detail send](../../apps/ordelo_agg/src/ordelo_wa_agent/progress.py#L135)
- [Current order grant verification](../../../OrdeloAgent/utils_common/web_ordering/order_access.py#L79)
- [Unwired signed peer commands](../../../OrdeloAgent/utils_common/ordelo_wa/peer_command.py#L1)
- [Phase-one order updates plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/ordelo-wa-conversation/order-updates.md)
