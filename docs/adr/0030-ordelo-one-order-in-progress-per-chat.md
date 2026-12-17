# ADR-0030: A shopping link cannot start an order while its chat has one in progress

- Status: Accepted
- Superseded in part by [ADR-0033](0033-ordelo-unpaid-checkouts-not-chat-orders.md) (unpaid checkouts are not in-progress chat orders)
- Date: 2026-12-08
- Decision owners: Restaurant platform owner and maintainers

## Context

On 8 December 2026 a customer started `STRK-ZFTM-29` from the Ordelo chat's
"Open menu" link and, two minutes later and while it still waited for the
restaurant, reopened the same link from the chat history and placed
`CRDO-YNPY-30`. The entry token had been claimed by the first checkout
(`ordelo_wa_entry_claim` was first-wins), so the second order was credited to
Ordelo but subscribed nothing: the chat never learned its number and the agent
could not answer about it.

## Decision

1. **One order at a time per chat.** While the phone number's current Ordelo
   chat thread is a retained thread (`retain_thread = True` in its checkpoint),
   a shopping link sent to that chat cannot start a new order. "In progress" is
   decided only from the chat agent's state, through the peer's existing
   readers (`ThreadDatabase.current`, `GraphRunner.snapshot`,
   `graph.in_progress`, `graph.open_order`); order rows are never used, so the
   block agrees with what the chat itself treats as in progress.
2. **Where it runs.** Storefront `/api/web/entry` (when the link opens) and
   OrdeloAgent `web_checkout.start()` (409 `order_in_progress`) both call
   OrdeloAgent `POST /web/entry/status`, which calls the peer's
   `POST /entry-status` with the SHA-256 of the entry token. The peer resolves
   the destination with `ordelo_wa_entry_destination` and returns only
   `in_progress` (order number, the peer's own public number) or `clear`. The
   customer's phone number never leaves the database or the peer. OrdeloAgent
   keeps the S1 fence and never reads peer checkpoints.
3. **Fail open.** Any error or a check slower than about 2 s lets the customer
   through. Only links carrying an entry token are checked.
4. **Expired links are still blocked** until the hourly purge removes the entry
   row (about a day after expiry); only claiming checks expiry.
5. **Every checkout claims the link** during its 24 hours
   (`ordelo_wa_entry_checkout`, one row per checkout thread), and each order it
   creates subscribes the chat. First-claim-wins is removed and the storefront
   no longer deletes the entry cookie after a checkout.
6. **`/entry-status` has no auth header.** It reveals one bit (and an order
   number) to someone who already holds the token, the same exposure as the
   link itself and as the unauthenticated `/web-chat`.

## Amendment (owner, 16 December 2026)

A collection order is released from retention after its ready-at or ready-to-collect update returns. The gate opens
immediately when no other unreleased order retains the chat; the released order remains linked for status and later
events cannot re-retain it.

## Consequences

- Accepted risk: subscriptions expire 23 h 50 m after the *link* was created,
  so a late re-claim can lose its subscription before the order finishes; its
  later events are dropped, `retain_thread` stays True and the chat blocks new
  links until the 24 h idle cap. Follow-up in OrdeloAgent `docs/to-do.md`.
- A forwarded link is blocked while the original chat has an order in
  progress, even for a different person. Accepted.
- `ordelo_wa_entry.claimed_thread_id` is kept for compatibility; drop it once
  the claim table has been live for 24 hours.

## References

- Release and live verification: OrdeloAgent `docs/releases/in-progress-block-and-saved-details-2026-12-08.md`
- Operations: OrdeloAgent `docs/ordelo-wa-operations.md` ("One order at a time and chat-link saved details")
- SQL: OrdeloAgent `ordelo_datamodels/ordering/ordelo_wa_entry.sql`
- OrdeloAgent `utils_common/ordelo_wa/entry.py`, `utils_common/web_ordering/web_checkout.py`
- Peer `apps/ordelo_agg/src/ordelo_wa_agent/app.py` (`/entry-status`), `runner.py`
- Storefront `components/ordelo/OrderInProgressNotice.tsx`, `app/api/web/entry/route.ts`
