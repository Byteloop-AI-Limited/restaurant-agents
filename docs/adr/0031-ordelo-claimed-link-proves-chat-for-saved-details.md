# ADR-0031: A claimed shopping link proves the chat for saved details

- Status: Accepted
- Date: 2026-12-08
- Decision owners: Restaurant platform owner and maintainers
- Supersedes: the "code only" rule in the SECURITY header of OrdeloAgent
  `ordelo_datamodels/ordering/ordelo_wa_profile.sql`; retires the
  `profile_return` (`ORDELO-RETURN-`) preflight.

## Context

The saved delivery address was offered only on chat-link (`?via=wa`)
checkouts, behind a chat code check. That is the wrong way round: a customer
who came from the chat already uses WhatsApp and should just get their address;
a customer from the plain web is the one who needs the code. A separate
`profile_return` preflight had been built but was never live and nothing could
start it.

## Decision

1. A checkout that claimed a shopping link proves that link's chat:
   `ordelo_wa_profile_session` returns the newest verified code check's
   destination, else the destination of the unexpired entry this checkout
   claimed. The checkout fills in that chat's saved delivery address with no
   code and allows Remember, Replace and Forget. The postcode-match rule stays.
2. Every other **delivery** checkout (plain web, an expired link) gets the code
   option. The code releases the saved address only; it does not subscribe the
   chat or move Sales credit. Existing rate limits stay. Collection checkouts
   get no saved details.
3. `ordelo_wa_profile_read` reports `proof: link | code`; the storefront hides
   the code button in link mode.
4. `ordelo_wa_profile_remember` creates the profile row (version 1) before its
   versioned update, so a link-proven chat with no saved row can Remember.
5. The `profile_return` preflight is removed from all three repositories; its
   database objects are dropped by
   `ordelo_datamodels/migrations/drop_ordelo_wa_profile_return.sql`.

## Consequences

- Accepted risk (owner, 8 December 2026): anyone holding a forwarded shopping
  link can see that chat's saved address when the postcode matches.
- The code check now applies to every web delivery checkout, so its volume and
  WhatsApp sends grow with plain web traffic.
- **Amended 19 December 2026 (OrdeloAgent ADR 0025, plan `plans/web-customer-contact`):**
  saved details now hold the customer's name and phone as well as the address, and
  they are offered for **collection** too, as contact only. Both proofs (the claimed
  link and the code check) work in both modes. A collection checkout never clears the
  last saved delivery postcode. Forget takes a scope (address, contact or all).

## References

- Release and live verification: OrdeloAgent `docs/releases/in-progress-block-and-saved-details-2026-12-08.md`
- Operations: OrdeloAgent `docs/ordelo-wa-operations.md` ("One order at a time and chat-link saved details")
- SQL: OrdeloAgent `ordelo_datamodels/ordering/ordelo_wa_profile.sql`
- Storefront `components/ordelo/SavedDetails.tsx`, `components/ordelo/CheckoutFlow.tsx`
- Related: [ADR-0030](0030-ordelo-one-order-in-progress-per-chat.md)
