# Architecture Decision Records

ADRs preserve significant platform decisions and their consequences. They are
append-only decision history: do not rewrite an accepted ADR to change the
decision; add a new ADR that supersedes it.

## Status Vocabulary

- **Proposed**: under active discussion and not yet governing.
- **Accepted**: approved and governing current changes.
- **Superseded**: replaced by a later ADR, which must be linked.
- **Deprecated**: retained for history but no longer recommended.

## Index

| ADR | Status | Decision |
| --- | --- | --- |
| [0001](0001-platform-boundary-and-external-contexts.md) | Accepted | Platform boundary and external contexts |
| [0002](0002-independent-applications-share-one-runtime-package.md) | Accepted | Independent apps share one runtime package |
| [0003](0003-one-isolated-runtime-and-whatsapp-client-per-application.md) | Accepted | One isolated runtime and WhatsApp client per app |
| [0004](0004-app-owned-prompts-and-minimal-agent-customization.md) | Accepted | App-owned prompts and minimal Agent customization |
| [0005](0005-food-order-is-the-authoritative-order-aggregate.md) | Accepted | FoodOrder is the authoritative order aggregate |
| [0006](0006-external-payment-and-fulfilment-authority.md) | Accepted | External payment and fulfilment authority |
| [0007](0007-separate-restaurant-identity-presentation-and-master-data.md) | Accepted | Separate Restaurant identity, presentation, and master data |
| [0008](0008-markdown-is-the-documentation-source-of-truth.md) | Accepted | Markdown is the documentation source of truth |
| [0009](0009-canonical-food-order-model-without-catalog-writer.md) | Accepted | Canonical FoodOrder model without an internal catalog writer |
| [0010](0010-remove-live-whatsapp-simulation-commands.md) | Superseded | Remove live WhatsApp simulation commands from the shared runtime |
| [0011](0011-explicit-settings-composition-lifecycle.md) | Accepted | Load settings at the application composition root |
| [0012](0012-restore-paid3100-payment-simulation.md) | Accepted | Restore the `/paid3100` payment simulation |
| [0013](0013-runtime-rendered-prompts-and-service-order-cutoffs.md) | Accepted | Runtime-rendered prompts and service order cutoffs |
| [0014](0014-ordelo-owned-complaint-admin-notifications.md) | Superseded | Ordelo-owned complaint admin notifications |
| [0015](0015-app-owned-enquiry-menus.md) | Superseded | App-owned bounded enquiry menus |
| [0016](0016-runtime-owned-operational-lookup-cache.md) | Accepted | Runtime-owned operational lookup cache |
| [0017](0017-ordelo-owned-feedback-admin-notifications.md) | Accepted | Ordelo-owned feedback admin notifications |
| [0018](0018-retained-specialist-lifecycle-and-service-selection.md) | Accepted | Retained specialist lifecycle and service selection (extended by 0038) |
| [0019](0019-walocation-customer-rider-location-client-integration.md) | Accepted | WaLocation customer rider-location client integration |
| [0020](0020-app-owned-restaurant-selection.md) | Accepted | App-owned restaurant selection for multi-brand apps (cutover consequence amended by 0037) |
| [0021](0021-optional-standard-dine-in-node.md) | Accepted | Optional standard dine-in node |
| [0022](0022-disable-webhook-signature-validation.md) | Accepted | Disable webhook signature validation |
| [0023](0023-sectionlist-enquiry-menus.md) | Superseded | WhatsApp SectionList enquiry menus with an app-owned extra option |
| [0024](0024-per-brand-enquiry-rows.md) | Accepted | Per-brand enquiry rows and tool-response-only transfer guards |
| [0025](0025-overwatch-project-cache-reset.md) | Accepted | Overwatch project cache reset and URL diagnostics |
| [0026](0026-ordelo-whatsapp-peer-application.md) | Accepted | Ordelo WhatsApp peer application outside the restaurant factory |
| [0027](0027-ordelo-whatsapp-proved-order-access.md) | Accepted | Ordelo WhatsApp proved order access through opaque tickets and proof RPCs |
| [0028](0028-ordelo-whatsapp-marketing-consent.md) | Accepted | Ordelo-branded marketing consent and atomic dual STOP |
| [0029](0029-ordelo-peer-conversation-follows-sfcs-agent-pattern.md) | Accepted | Ordelo peer conversation follows the SFCS agent pattern (amends 0026; supersedes parts of 0027 and 0028) |
| [0030](0030-ordelo-one-order-in-progress-per-chat.md) | Accepted | A shopping link cannot start an order while its chat has one in progress |
| [0031](0031-ordelo-claimed-link-proves-chat-for-saved-details.md) | Accepted | A claimed shopping link proves the chat for saved details (retires profile_return) |
| [0032](0032-ordelo-wa-prelaunch-guard.md) | Accepted | Hold public Ordelo WhatsApp conversations |
| [0033](0033-ordelo-unpaid-checkouts-not-chat-orders.md) | Accepted | Unpaid checkouts are not chat orders; paid order-started chats |
| [0034](0034-peer-application-diagnostics.md) | Accepted | Peer applications may provide their own diagnostic routes |
| [0035](0035-retire-ordelo-whatsapp-stop-shortcut.md) | Accepted | Retire the Ordelo WhatsApp STOP shortcut; withdraw by intent (supersedes the STOP parts of 0028 and 0029) |
| [0036](0036-shared-order-support-for-restaurant-chats.md) | Accepted | Restaurant chats share the order-support module with restaurant-order authorisation |
| [0037](0037-elas-cutover-closes-legacy-threads.md) | Accepted | ELAS cutover closes legacy threads (amends the cutover consequence of 0020) |
| [0038](0038-failed-delivery-terminal-event.md) | Accepted | Failed Delivery is a terminal fulfilment event (extends 0018) |

## Creating an ADR

Use the next four-digit number and include:

1. Title, status, date, and decision owners.
2. Context and the concrete pressure requiring a decision.
3. Decision stated in enforceable language.
4. Consequences, including tradeoffs and follow-up work.
5. Code and documentation references.

Architectural changes must also satisfy `CONSTITUTION.md`; an ADR cannot
silently override the constitution.
