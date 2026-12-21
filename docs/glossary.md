# Restaurant Platform Glossary

This glossary defines the ubiquitous language for `restaurant-agents`. Code,
tests, ADRs, prompts, and future agent changes should use these terms
consistently. Terms owned by external systems describe only the contract visible
to this repository.

## A

### Agent

Avoid using this word alone. Use **Restaurant Agent runtime** for the shared
system, **Named Agent** for a LangGraph node, **Restaurant Application** for a
deployed app, and **coding agent** for an automated code contributor.

### AgentBindings

An immutable composition record containing the framework-native callback-data
type and service-selection sender required by shared WhatsApp handlers. It is
application input to the shared web factory, not a plugin registry.

### AgentState

The LangGraph checkpoint state used to continue a conversation and route among
Named Agents. It is runtime workflow state, not authoritative customer, order,
payment, or fulfilment data.

### Aggregate

A consistency boundary whose persisted record is authoritative for a business
concept. `FoodOrder` is the platform's order aggregate. `AgentState`,
`DeliverySummary`, and `TakeawaySummaryData` are not aggregates.

## B

### Bounded Context

A boundary within which terms and authority have one consistent meaning. This
repository contains contexts for application identity, customers and consent,
conversation runtime, Agent orchestration, ordering, service availability, and
integration with external payment and fulfilment systems.

## C

### Chat Thread

One Ordelo WhatsApp conversation with one customer number in the Peer
Application, from its first customer message or order update until closure. It is the `ORDELO_WA`
Thread that the peer's conversation graph runs on, distinct from a web thread.

### Checkout Grace

A configurable interval (0–30 minutes, default 15) after qualifying checkout
activity during which an idle Ordelo chat stays open, subject to the 24-hour cap.
Unpaid order activity qualifies only within its 35-minute acceptance window.

### Close Due

The idle deadline used by the stale job and peer recheck: the later of last
access plus the idle timeout and latest qualifying checkout activity plus grace.
Paid-order retention and the 24-hour cap are separate checks.

### ContextSchema

The per-run LangGraph context carrying the exact application runtime resources,
including the WhatsApp client, database pool, recipient, Restaurant identity,
presentation, project/payment settings, and Ordelo client. It is execution context, not
persisted domain state.

### Customer

The person interacting with a Restaurant Application. `CustomerMaster` is the
persisted cross-Restaurant customer record. In the current WhatsApp channel,
`cust_id` is the customer's WhatsApp number.

### Customer-Restaurant Relationship

The per-Restaurant relationship represented by `CustRestMap`, keyed by
`(cust_id, rest_ref)`. It owns marketing-consent state and its timestamp; that
state does not belong in `CustomerMaster` or `AgentState`.

## D

### Delivery Address Confirmation

The customer's acceptance of the delivery address shown on the latest address
confirmation card, given by tapping Yes or by replying with a simple yes
("ok" and "I have updated the address" are not one). It applies only to the
address on that card; any later address change makes the address unconfirmed
again. A delivery order cannot reach the minimum-order value or menu without it.
_Avoid_: address verified, address approved.

### Delivery-Instruction Update

A saved revision of what a customer wants the rider to do for a linked
delivery order, not a change of address. Saving, notifying the rider and
rider acknowledgement are separate outcomes.

### DeliverySummary

An incoming fulfilment contract payload describing a delivery workflow update.
It reports external fulfilment state and is not an order aggregate or source of
truth.

### Dine-in Agent

The optional standard `dinein_agent` Named Agent, constructed only when an
app supplies `RestaurantPrompts.dinein` (ADR-0021). It owns table
reservation and reservation-status tools and the same transfer contract as
every other standard agent; an app that does not configure it never
constructs or reaches this node.

## E

### Escalation

A request to pass a support issue about a customer's order to Overwatch, from
the Ordelo WhatsApp chat or a restaurant's own chat. It records a Support Case
for review; it neither changes the order, cancels it nor refunds it, and does
not promise a reply.
_Avoid_: complaint (see Restaurant Feedback), ticket.

### External Bounded Context

A system whose internal model is outside this repository. The platform
documents only its visible commands, events, payloads, and authority. Current
external contexts include Meta WhatsApp, Ordelo/rider/takeaway fulfilment,
payment services, and address/geocoding providers.

### Enquiry Menu

An app-owned, bounded WhatsApp SectionList for non-order triage (ADR-0023).
It contains one prompt, a `button_title` (the SectionList opener), and one
to ten `EnquiryOption` values; it passes through `RestaurantPresentation` so
callback and triage-tool paths show the same restaurant-specific choices.
Opened from the third static service button
(`RestaurantPresentation.enquiry_button_label`, default "More options").

### Enquiry Option

One visible Enquiry Menu list row (title, canonical customer intent, and an
optional description) placed in its `/SelectEnquiry` callback. It is
customer-facing composition data, not a graph node, callback registry, or
persisted state. An option whose fulfilment requires a different standard
node (for example a dine-in booking option) still activates
`triage_agent`, exactly like every other option — the LLM transfers from
there via the node's own guarded tool. An option may also be restricted to
specific brands of a multi-restaurant app via `only_for_rest_refs` (ADR-0024)
— a restricted row never renders for a Selected Restaurant it does not name,
regardless of whether the underlying tool would also guard against it.

## F

### Failed Delivery

A delivery that ended after pickup without reaching the customer, recorded by
operations with a reason (first reason: refused by the customer). It is a
terminal fulfilment outcome; it is neither a cancellation nor a refund.
_Avoid_: cancelled delivery, undelivered.

### FoodOrder

The authoritative persisted order aggregate. Delivery and takeaway are
fulfilment variants of one FoodOrder, not separate order aggregates. Order items
belong to the FoodOrder consistency boundary. The absence of an internal
catalog-order writer does not transfer aggregate authority to a payment or
fulfilment integration.

### Fulfilment Projection

The persisted local view of delivery or takeaway progress associated with a
FoodOrder. External Ordelo/rider/takeaway workflows are authoritative; the local
projection follows their events, and `AgentState` may cache it for conversation
flow.

### Fulfilment Type

The FoodOrder variant describing how the customer receives the order. The
standard values are delivery and takeaway/collection. Fulfilment type selects a
workflow without changing FoodOrder identity.

## G

### GraphAdapter

A structural protocol exposing the graph run and debug operations consumed by
the shared web layer. A standard app uses `RestaurantGraphAdapter`; an app owns
another implementation only when graph, state, routing, checkpointing, repair,
or debug semantics are incompatible with the standard contract.

### GraphAdapterFactory

A function type, `RestaurantRuntime -> GraphAdapter`. It is not a factory class
or registry. Each app normally supplies a partially applied
`RestaurantGraphAdapter` constructor with its prompts already bound.

## L

### Linked Order

An order whose WhatsApp updates were set up through an ordering link sent by a
Chat Thread or an invitation redeemed in it. The subscription binds the order
to the destination; a matching phone number alone does not link an order. A paid
order event can start a new Chat Thread when the previous one is closed.

## N

### Named Agent

One node in the standard LangGraph: `triage_agent`, `delivery_agent`, or
`takeaway_agent`. A Named Agent is not a deployment or an independent service.

## O

### Order Event

One versioned row of OrdeloAgent's `ordelo_wa_order_event` queue for a Linked
Order: a milestone snapshot plus the order's customer events not yet carried by
an earlier row. Versions rise per order. The claim resolves the current Chat Thread for the
subscription's destination. A paid event may open a thread; an unpaid event uses
only an active thread, or is dropped with `no_chat`. The Peer Application records an eligible
event there and sends an update when one is due. A newer pending row carries forward a superseded
row's events. Versions already recorded or older leave the thread state unchanged.

### Order-started Chat

A Chat Thread created by a paid order claim when no chat is active. The peer
seeds the earlier WhatsApp name when available, sends the paid receipt, and
then greets and states the current status. Later customer replies resume it.

### OrderItem

A persisted line item belonging to a FoodOrder. It has no independent business
lifecycle outside its order. Its canonical runtime model is independent of any
database-writer implementation.

### Operational Lookup Cache

The per-RestaurantRuntime, process-local TTL cache for stable operational
configuration: application URLs, RestaurantMaster, and the database-backed
Overwatch recipient list. It is not a source of truth and excludes
transactional customer, order, payment, fulfilment, and Thread data.

### Project Cache Reset

An Overwatch-only WhatsApp operational command that force-refreshes the
configured BNAT, SFCS, and ELAS application URLs from `ordelo_config` and
requests one process-local `scope=all` reset from each deployed application.
It is a best-effort fan-out, not a guarantee that every replica has been
cleared.

## P

### Peer Application

A workspace application that is not a restaurant, such as the Ordelo WhatsApp
peer (`apps/ordelo_agg`, app key `ORDELO_WA`). It keeps the isolation rules
of a Restaurant Application (own WABA namespace, one client, one worker, no
cross-app imports) but has no RestaurantIdentity and never uses
`create_restaurant_app`. See ADR-0026.

### Payment Projection

`FoodOrder.payment_status`, the platform's persisted view of the external
payment transaction. Authority flows from the external payment system to this
projection and then, if needed, to an `AgentState` runtime cache.

### Projection

A local representation derived from an authoritative source. A projection can
be rebuilt or reconciled and must not silently override its source.

## R

### Recipient

The WhatsApp destination/source identifier used at the messaging boundary. For
customer conversations it currently has the same value as `cust_id`, but the
term describes a channel role rather than customer identity.

### Retained Specialist Flow

The AgentState projection of paid or in-progress delivery/takeaway work. When
`retain_thread=True`, the current specialist owns the conversation and service
handoffs are blocked. A terminal fulfilment event releases the projection to
triage, clears order-scoped runtime fields, and permits future service
selection. This does not change the external order or fulfilment source of
truth.

### Restaurant Application

One independently deployed FastAPI/PyWa application, such as SFCS, BNAT, or
ELAS. It owns identity, presentation, prompts, entrypoint, Fly manifest, and
genuinely custom behavior. Applications do not import each other. Most
Restaurant Applications serve exactly one restaurant; ELAS is the first that
serves more than one behind a single `RestaurantIdentity` — see Restaurant
Selection.

### RestaurantChoice

One selectable restaurant brand within a `RestaurantSelection`: a `rest_ref`,
button title, customer-facing display name, canonical intent text, optional
logo URL, whether it offers dine-in, and optional per-brand overrides for
the delivery/takeaway promo caption and service-selection button labels
(each falling back to `RestaurantPresentation`'s value when unset). It is
app-owned composition data, not persisted state. Every WhatsApp button-title
field on `RestaurantChoice`/`RestaurantPresentation` is capped at 20
characters; `EnquiryOption.title` (a SectionList row, not a button) is
capped at 24. Both are validated at construction time.

### RestaurantIdentity

An immutable, app-owned routing and secret-namespace record containing
`rest_ref` and `waba_namespace`. It determines which Restaurant and WABA
namespace the running process may serve.

### RestaurantMaster

The authoritative persisted mutable operational Restaurant record. It owns
address, coordinates, administrators, venue service hours, and operational
settings. New-order cutoffs are derived from its service-hour schedule, not
persisted separately.

### RestaurantPresentation

The immutable, app-owned customer-facing branding record: display name, contact
phone, logo URL, service labels, and bounded interactive menu copy. It is
deliberately separate from RestaurantMaster's mutable operational data.

### RestaurantPrompts

An immutable record containing one application's complete triage, delivery, and
takeaway prompts, plus an optional dine-in prompt that activates the optional
standard Dine-in Agent (ADR-0021). Prompts are application-owned inputs to
the shared runtime.

### RestaurantRuntime

The immutable environment record assembled for exactly one Restaurant
Application. It contains identity, presentation, settings, and the exact async
and sync WhatsApp clients plus its Operational Lookup Cache. The record is
frozen, but referenced clients and services are effectful and mutable.

### Restaurant Selection

An app-owned `RestaurantSelection` config (prompt plus two or three
`RestaurantChoice` values) that gates ordering behind an explicit
"which restaurant?" step for an app serving more than one restaurant brand
(ADR-0020). Its absence (the default) leaves every selection-aware code path
inert. See Selected Restaurant for the corresponding runtime state.

### RestaurantSettingsBundle

The validated settings and external-client record loaded once at the
application composition root. Configuration model imports are side-effect free;
services receive bundle members through RestaurantRuntime, ContextSchema, or
explicit parameters.

## S

### Selected Restaurant

The customer's chosen restaurant brand, held in `AgentState["selected_rest_ref"]`
and set by exactly one writer: the `/SelectRestaurant` callback and the
`capture_restaurant_selected` triage tool (ADR-0020). Distinct from
`rest_ref` (the invariant, always-seeded application identity) — code must
never treat `rest_ref` as evidence that a restaurant has been selected.
Selection is preserved across a completed order and cleared only by a fresh
thread.

### Service Hours

The RestaurantMaster-owned weekly availability schedule. `WeeklySchedule` is
the parsed runtime value used to determine open/closed behavior and the next
opening time.

It may also hold one-date overrides under `"dates"` (`{"YYYY-MM-DD": [[open,
close], ...]}`, London dates), set from the Ordelo restaurant dashboard. A
date's list replaces that weekday's hours on that date only, and
`[["00:00","00:01"]]` (or `[]`) means closed all day. The previous day's
past-midnight hours do not spill into an overridden date. `parse_dates` and
`WeeklySchedule.intervals_on` implement the rule. It is shared with OrdeloAgent
(`ordelo_datamodels/restaurant_admin/restaurant_service_hours.sql`), which also
refuses new orders on a closed date at order creation.

### Venue Hours

The RestaurantMaster `service_hours_json` schedule governing whether the
restaurant can receive WhatsApp messages and enquiries.

### Order Cutoff

A RestaurantMaster per-service number of minutes before an active venue-hours
interval ends when new delivery or takeaway orders stop. It does not close the
venue or invalidate existing order/payment/status flows.

### Overwatch Recipient

A recipient listed in Ordelo's `ordelo_config.overwatch_list`, permitted to
exercise the complete restaurant-agent flow outside venue hours and per-service
new-order cutoffs. It is a bounded verification bypass, not a customer
entitlement; an unreadable list fails closed.

### Restaurant Feedback

An ephemeral customer report of any sentiment — praise, a suggestion, or a
problem — containing customer context, optional order reference, and concise
description. Ordelo validates the restaurant and schedules notifications to
its current administrators; it is not persisted by the WhatsApp app.

### Admin Notification Scheduled

The accepted Ordelo outcome meaning notification work was queued in background
tasks. It does not mean every administrator has received the WhatsApp message.

### Source of Truth

The system authorized to establish a fact. For orders this is persisted
FoodOrder data; for payments and fulfilment it begins in the respective
external system; runtime graph state is never the business source of truth.

### Support Case

An OrdeloAgent-owned record of an escalated issue. An open case is grouped
by category and order, or by category and chat when there is no order.

## T

### TakeawaySummaryData

An incoming fulfilment contract payload describing takeaway preparation or
pickup progress. It is not a separate order aggregate.

### Thread

A persisted conversation-session record scoped by Restaurant and recipient. It
manages active/inactive lifecycle, correlation, and retention, but remains
runtime orchestration state rather than business truth. The customer-accessible
`/reset` is an Overwatch-only operational escape hatch that starts a new Thread
lifecycle. Regular customers cannot use it to abandon an in-progress order.

### Turn-Ending Tool

In the Ordelo peer graph, a tool that handles the reply or lifecycle step
and ends the current turn rather than returning control to the model.

## U

### Unpaid Checkout / Unfinished Checkout

A web checkout whose order still has `payment_status='requires_payment'`. It
is not a chat order or an order in progress: it does not retain a chat, block a
menu link, appear in chat status, or create a thread. See [ADR-0033](adr/0033-ordelo-unpaid-checkouts-not-chat-orders.md).

## W

### WhatsApp public hold

The Ordelo WhatsApp peer's optional inbound mode for pausing public access
to the assistant. Overwatch numbers can still reach the assistant. Other
senders receive a hold card. The pre-launch card links to Orpington. See [ADR-0032](adr/0032-ordelo-wa-prelaunch-guard.md).


### WABA Namespace

The application-owned key selecting one complete WhatsApp Business Account
configuration. Startup loads only the requested namespace and never falls back
to another application's values.

### WaLocation

Ordelo's on-demand WhatsApp rider-location client integration. A customer's
`request_rider_location` tool call posts to Ordelo's open
`POST /wa-request-location`, which validates the exact
`delivery_inflight(order_number, dispatch_id, rider_id)` assignment and either
reuses a location observation no more than five minutes old or asks the rider
for their current WhatsApp location. Ordelo posts the result to this app's
`POST /rider-event-hooks/{rest_ref}/wa-location-response` callback, which
resends a WhatsApp pin only after revalidating retained, picked-up,
matching-order state. See
`docs/wa_location_restaurant_agents_integration.md` in OrdeloAgent for the
full contract.

### Webhook Event

An incoming message at an HTTP integration boundary reporting an external fact
or requesting an operation. Payload validation and Restaurant isolation occur
before graph calls or side effects.
