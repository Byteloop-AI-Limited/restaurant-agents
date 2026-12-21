# ELAS move to restaurant-agents and delivery-support fixes (incident ELAS-BCFR-20)

Status: the owner approved D1–D10 and D12–D17 on 20 Dec 2026. On 21 Dec the owner approved D11 and confirmed that rider payout stays manual with Overwatch, outside this implementation. The review findings and agreed changes are in §10; §10.1 lists what the follow-up code check added and §10.2 the owner's answers to its four questions (21 Dec). No question is open. Supersedes the restaurant-side items (B1–B6) of
OrdeloAgent `plans/2026-12-20-elas-bcfr-20-incident-fixes.md`; the rider-side items (A1, A2, A3, A5) are carried here
as cross-repo work packages.

Related decisions: [ADR-0036](../docs/adr/0036-shared-order-support-for-restaurant-chats.md),
[ADR-0037](../docs/adr/0037-elas-cutover-closes-legacy-threads.md),
[ADR-0038](../docs/adr/0038-failed-delivery-terminal-event.md), ADR-0004, ADR-0018, ADR-0019, ADR-0020.
Glossary terms added or changed: Delivery Address Confirmation, Escalation, Failed Delivery.

## 1. Goal

1. ELAS customers are served by `apps/elas` (built on `restaurant-agent-runtime`), not the legacy `~/bloop/elai`
   deployment on App Runner, with the same health check and idle suspend as BNAT.
2. Every fault seen in ELAS-BCFR-20 is fixed once, in the shared runtime, so SFCS, BNAT and ELAS all get the fix in
   one coordinated release.
3. BNAT and ELAS (and SFCS) are assembled from the same runtime factories and share the remaining per-app artefacts
   (prompt loading, contract tests, the secrets script).

Two rules govern implementation:

- **The model and graph always run.** The model writes customer- and rider-facing conversational replies. Code handles structured cards, trusted taps and the numeric input in D15. Tools guard state; taps, hooks and timers enter the graph as factual system cues. Existing direct sends outside the incident flows are identified in §10.
- **Refunds are manual.** No agent refunds, promises a refund or authorises one, and nothing does so automatically.

## 2. The incident in one table

| # | What happened (ELAS-BCFR-20, 20 Dec 2026) | Root cause | Fixed by |
|---|---|---|---|
| F1 | The rider sent the right restaurant code (60) five times; the agent never checked it | The rider model (`gpt-4.1-mini`) does not call `verify_restaurant_confirmation_code` for a bare number once notification turns are in the history (replay: 0/15) | OA-1 (A1) |
| F2 | The rider's typed "Yes" unexpectedly opened the cancellation buttons | The model requested confirmation without a cancellation request. The actual cancellation already requires a trusted tap | OA-1 (A2) |
| F3 | "I have updated the address" counted as confirming the address; the customer got four confirmation prompts | The frontend short link prefills that text; the address-update hook injects a synthetic HumanMessage; `calculate_min_order_value` has no confirmation guard | RA-1, FE-1 |
| F4 | "Riverside Court" never appeared on the card | The card reads `building`, the customer record has `building_name`; the delivery-calculation select drops it | RA-1 |
| F5 | Floor and entry notes never reached the rider | The restaurant delivery agent has no instruction-update tool | RA-2, OA-0 |
| F6 | "I want a refund" went nowhere; the agent promised to escalate and could not | No escalation tool on the delivery agent; `transfer_to_triage` blocked while retained; Restaurant Feedback is triage-only. In the new runtime a refund message is also answered by a fixed pre-model reply | RA-2, OA-0, D11 |
| F7 | The customer refused the food after pickup; nothing closed the job | No Failed Delivery outcome; the dispatch stayed `pickedup` and reminders kept firing | OA-2, RA-3 |
| F8 | The card was charged, and nothing recorded the capture for this WhatsApp order | `capture_delivery_payment` result is not written back | OA-3 (A5) |

## 3. Decisions

| ID | Decision | Source |
|---|---|---|
| D1 | ELAS moves to `apps/elas` in this repo; legacy `elai` is retired after cutover | Owner |
| D2 | The card is still charged when the rider accepts | Owner |
| D3 | Refunds stay manual; the agent never refunds or promises one | Owner |
| D4 | Refused after pickup is a new scenario: Failed Delivery (ADR-0038) | Owner |
| D5 | Design follows `ordelo_agg` for support cases (Escalation, Delivery-Instruction Update) | Owner |
| D6 | Delivery Address Confirmation is a tapped Yes, or a typed simple yes judged by the model, which then calls a confirmation tool that makes the same pending-card check. "ok" and "I have updated the address" are not confirmations | Owner (Q3, Q4) |
| D7 | The address-update short link opens the chat with no prefilled text | Owner (Q5) |
| D8 | Escalation and Delivery-Instruction Update come from one runtime module with two authorisation adapters; restaurant-order RPCs in OrdeloAgent (ADR-0036) | Owner (Q6, Q7) |
| D9 | During a retained delivery, order problems go to Escalation only; Restaurant Feedback stays on triage | Owner (Q8) |
| D10 | New Escalation category `refused_delivery`; Failed Delivery is recorded by operations | Owner (Q9) |
| D11 | Refund status is not something an agent can look up, because refunds are manual. On a refund request, or a question about a refund, the agent raises the case and then tells the customer that our customer service team has been notified of the refund request and will be in touch. It never says a refund was made, is on its way or will be made, and gives no reply time | Owner, 21 Dec 2026 |
| D12 | Assembly kit: runtime prompt loader, runtime contract-test kit, one parameterised secrets script; `fly.toml` and `main.py` stay per app | Owner (Q10) |
| D13 | The owner chooses when to switch and does it manually, only after the testing gates pass; open ELAS threads are closed at the switch (ADR-0037) | Owner (Q11) |
| D14 | Idle suspend means no in-flight work (requests, jobs, agent runs) for the idle window, not "no open threads"; a hook wakes a suspended Machine | Owner (Q12) |
| D15 | Rider code (F1): `agent_node` emits the verify tool call itself for a bare 1–3 digit message on an unverified job; the model writes the reply from the tool result | Owner (Q13) |
| D16 | The support tools ship for SFCS, BNAT and ELAS in the same release | Owner (Q14) |
| D17 | Testing uses the local verification loop (`verify-test-order-local-setup`), driven by the implementing agent with the owner. ELAS has no separate WhatsApp account, so ELAS runs locally behind the Cloudflare tunnel and its callback URL is pointed at the local app for the run, as for `ordelo_agg` | Owner (Q15; 21 Dec 2026) |
| D18 | The universal rider codes 77 (restaurant) and 44 (customer) stay, on every order | Owner, 21 Dec 2026 |
| D19 | ELAS and CHKS are in `test` mode during the live ELAS run, and return to their earlier modes afterwards | Owner, 21 Dec 2026 |
| D20 | `ordelo_stack` points at the local services before implementation starts, switched with `python -m ordelo_env` (database-operations skill). Port 3101 is kept for the ELAS app, so the two Ordelo chat services (`ordelo_wa_api`, `ordelo_agg_waba`) stay on prod | Owner, 21 Dec 2026 |

Out of scope: the per-thread coordinator (architecture candidate 6); changes to how the card is charged; automatic
refunds; rider payout (manual with Overwatch, including Failed Delivery); Restaurant Feedback changes; rider-location unification with the peer's ticketed pin.

## 4. Design

### 4.1 Delivery Address Confirmation module (candidates 1 and 5)

New runtime module `rest_agent/delivery_address.py`, the only writer of `is_delivery_address_confirmed`.

Keep the small module interface: `record_card_sent`, `confirm`, `address_changed` and `require_confirmed`. Pass the actual card or turn identity into `confirm` and return a finite outcome plus the state update. The pending record belongs to one recipient, thread and delivery flow. Store the card identifier and version of the address actually shown. Derive the address version from a normalized projection of delivery-relevant fields, including location used for pricing. Keep the confirmed version after consuming the pending card.

- Send one card for a pending version. Record it on successful send. Put a short opaque `card_id` in the callback data of both buttons (WhatsApp allows 256 characters and the payload is about 180 today with the default header; drop `ai_msg` and `human_msg` from it, derive that text from `response`, and assert the limit in a test). Both Yes and Update must match the actual sender, active flow and outstanding `card_id`. A button without a `card_id` (sent before this release) is stale. A tap on A after B is shown must leave B untouched, even if both cards displayed the same address.
- Typed confirmation uses the same pending-card check. Accept a simple affirmative only when the latest outstanding question to that customer is this address card. An intervening question, stale quoted reply, form acknowledgement, duplicate or unrelated “yes” gives no confirmation. Keep D6’s model judgement over the wording.
- **No lock; check the version at every use.** A graph turn keeps its state in memory, so a hook that writes state during a turn can be overwritten, and a lock around the hooks alone would not prevent that. The `customer_master` row is therefore the authority. `confirm` re-reads it and succeeds only if its version equals the pending card's version. Pricing and menu send compare it with the confirmed version again. A lost state write then costs the customer one extra card and can never price a different address. This also keeps the rule in `plans/serialize-takeaway-lifecycle-graph-executions.md` that delivery paths take no lock.
- On an actual address change invalidate the pending and confirmed versions, minimum order and delivery-area calculation. Coalesce duplicate form hooks and ignore stale updates. An update-link request alone does not establish a new address. A late form hook must not reopen a paid order or overwrite its delivery address.
- The form hook supplies the persisted customer projection as a system cue. The model can request one new card. Remove the synthetic customer message and the direct acknowledgement. Clear card state on release, reset and new flow. Old SFCS/BNAT checkpoints without a verifiable card version require a fresh card on the next pre-payment delivery step. Existing paid orders keep their fulfilment flow.
- Both calculation and menu refuse before any DB work when confirmation is absent. Once confirmed, compare the authoritative row read for pricing with the confirmed version and invalidate on mismatch. Version fields: `house_number`, `building_name`, `street_name`, `city`, `postcode`, `lat`, `lon`. Cover both the out-of-area reset and menu send. A guard followed by an unchecked fresh DB read still prices the wrong address.
- RA-1 owns the card payload, send result and new-thread address seed as well as the tools and hook. The reset keys in `released_specialist_state` are added in wave 0. Test stale Yes **and** Update, duplicate taps/form hooks, concurrent edit/tap, a form hook overwritten by a running turn, intervening questions, old checkpoints, form-after-payment and failed card send. The graph receives the factual outcome and the model writes the reply.

### 4.2 Customer address projection (candidate 2)

One function `delivery_address_from_customer(customer: CustomerMaster) -> DeliveryAddress` in the same module (or
`services/ordelo_service/datamodels/`), used by the card sender, `calculate_min_order_value` and the state update.
It normalizes `building_name` (falling back to legacy `building`) and is used when seeding new thread state as well as after form updates. `agent_wa_senders.confirm_delivery_address_wa` stops reading
`building`; the select in `calculate_min_order_value` includes `building_name` and no longer overwrites the projected
address with a narrower dict.

### 4.3 Order support module (candidate 3, ADR-0036)

New runtime package `rest_agent/order_support/`:
- `core.py`: `raise_support_case(port, sender, *, category, summary, order) -> SupportOutcome` and
  `save_delivery_instructions(port, sender, *, note, order) -> InstructionOutcome`, moved from
  `apps/ordelo_agg/src/ordelo_wa_agent/support_tools.py` (`escalate`, `update_instructions`), with the categories
  list plus `refused_delivery` and the finite result sets. No reply text is produced here.
- `adapters.py`: `ChatSubscriptionAdapter` (wraps the peer's existing progress RPC port: `ordelo_wa_support_raise`,
  `rider_instruction_save`) and `RestaurantOrderAdapter` (calls the new `restaurant_support_raise` and
  `restaurant_rider_instruction_save` with the service-role client via `asyncio.to_thread`).
- `tools.py`: `order_support_tools(adapter_factory) -> list[BaseTool]` with `escalate_to_overwatch` and
  `update_delivery_instructions`. The tools use the retained order number and the sender from the current inbound customer context. The model supplies only category, summary or note. Require a current retained delivery order. AgentState.rest_ref is the app identity and selected_rest_ref is a browsing choice. The tool passes the retained order number, the inbound sender and the app’s allowed brands (identity plus `RestaurantSelection` choices). The RPC reads the persisted WhatsApp order, derives its brand from the order-number prefix (`food_order` has no brand column), and authorises only when the brand is allowed and the order’s recipient is the sender. Neither `rest_ref` nor `selected_rest_ref` from state is used for authorisation. CHKS stays CHKS for order authorization and routes to the canonical ELAS app. Missing, ambiguous and mismatched orders return no_access without creating a case. The retained-delivery tools belong on delivery (ADR-0036). The narrowly scoped refund escalation described below uses the same order authorization.
- The peer keeps its existing linked/selected/tracked order resolution, optional linked order argument, no-order chat escalation, collection status enrichment and rider-location tool. Restaurant callers cannot use the peer’s no-order fallback. Reject order changes from the model on the restaurant tools. Test both adapters’ different contracts, including two orders from the same sender.
- OA-0 migrates the installed support-case category CHECK as well as the RPC allowlist; editing CREATE TABLE IF NOT EXISTS alone leaves the old CHECK in place. Apply grants/revokes to the new shared internals and wrappers. Exercise both RPC families with their real roles on a database upgraded from the current schema. Include wrong sender, wrong brand, web-origin, missing order, revoked peer subscription, deduplication and transactions with simultaneous raises.
- Instruction saved, rider notified and rider acknowledged are different results. Preserve the existing unclear result for legacy mixed notes and prevent any delayed save/apply/notify for a failed job. Reply from the actual result. Escalation may be reported as recorded only when the tool confirms it; delivery of an Overwatch alert is a separate fact.

**Refund handling (D11).** Remove the global refund intercept. The graph handles requests, questions and mixed messages, and the model writes one reply. There is no refund lookup: no RPC, no tool, and nothing in state that tells the model a refund was made.

- A refund request, or a question about where a refund is, calls `escalate_to_overwatch` with `refund_request`. The case result decides what the model may say:

  | Result | What the model tells the customer, in its own words |
  |---|---|
  | `raised`, `reminded`, `recent` | Our customer service team has been notified of the refund request and will be in touch |
  | `unavailable`, `error`, `invalid` | The request could not be passed on just now. It never says the team was notified; it gives the restaurant contact when known |
  | `no_access` | That order cannot be found for this customer; ask which order it is |

  Asking again about the same order does not open a second case: the RPC keeps one open case per order and category and returns `recent` or `reminded`. A general question ("do you give refunds?") raises no case.
- Cover takeaway, ELAS dine-in, triage and post-release turns, which lose the global intercept too. The general delivery-support and instruction tools stay on delivery. Elsewhere, expose a narrow refund-case action backed by the same authorised case RPC. It cannot submit instructions, and it needs a verified order: resolve it from the owning order or thread, or ask the customer for the order number and verify ownership. Never silently select the sender’s latest order. Ordinary post-order Restaurant Feedback stays on triage.
- **No-rider notice.** The timeout notice says "Your refund has been issued" today (`NO_RIDER_REFUND_ISSUED_MESSAGE`). Replace it with a factual cue to the graph: no driver was found and the order is closed; the hold on the card was released only when the event says `payment_cancelled: true`. It never mentions a refund. If the customer then asks about one, the rule above applies.
- **Order page and Ordelo chat.** The same rule applies there. `order_progress` stops returning `refunded`; a cancelled order whose card was charged returns `refund_pending`. The page and the peer reword that state: the card was charged and our customer service team handles the refund. Today they say "Your payment is being refunded" and "We’re arranging your refund", which nobody has confirmed. Readers still accept an old stored `refunded` and show it with the same wording. The peer’s refund rule (`ordelo_agg/graph.py:258-275`) may say the team "will be in touch" once a `refund_request` case is recorded, for that category only. When it raises the case (after the customer declines to call the restaurant) and its ban on reply times stay as they are.
- Offline and live scenarios check tool choice and wording for refund-only, mixed and repeated requests and for case-service failures. Amend ADR-0018 during implementation.

### 4.4 Failed Delivery (ADR-0038)

- **Producer and authority (OA-0/OA-2).** The database-operations skill is the first operator entry point. Keep the recording command outside the customer/rider tool grants; the event consumer can verify the committed outcome and cannot create it. Only operations record the post-pickup refusal, against the current dispatch and order with an operator identity, reason and time. A rider asking to exit, a customer complaint and a Support Case can alert operations; none authorizes recording failure. In one transaction guard the pickup-to-failed transition, update dispatch/detail/summary, remove the matching in-flight row, stop pending reminders and record a durable event for downstream handling. Duplicate operator submissions return the first result. Guard the competing completion function and its callers with the same transition discipline so a late completion cannot overwrite failure or emit a delivered notice. Both functions lock the dispatch row first. `dispatch_complete_func` keeps its signature and `text` return and now returns `completed`, `already_completed`, `already_failed` or `not_active`; it accepts `assigned` as well as `pickedup`, because the customer code can be accepted today without the restaurant code. `delivery_record_failed(p_order_number, p_dispatch_id, p_reason, p_operator)` returns `recorded`, `already_failed`, `already_completed` or `not_picked_up`. No charge, cancellation or refund follows this transition.
- **Durable work item.** `delivery_record_failed` writes one row to a new table `delivery_failure` (order, dispatch, reason, operator, recorded time, `event_key`, and separate progress for customer release, customer notice, rider-thread close and rider notice). In the same transaction it writes a `delivery_failed` row to `order_customer_event`, so the order page and the peer chat see it. That event must not carry the `delivery-failed` webhook key registered below. Give it a different, unmapped `webhook_type`, so the notifier marks it skipped as it does for `rider_instructions_acknowledged`. With the mapped key the notifier would post it once more on its own. Test that dispatching this outbox row ends as `skipped`. `customer_notifier` and its one-attempt rule stay unchanged.
- **Sender.** `reconcile_failed_deliveries()` in OrdeloAgent is woken every minute by the existing `/customer-hooks/outbox-sweep` job and once straight after the operator records the failure. For each unfinished row it posts the delivery-summary object at the JSON root, as for `delivery-timedout`, to `/rider-event-hooks/{canonical_app_ref}/delivery-failed`, adding `dispatch_id`, `event_key` and `reason="refused_by_customer"`. Register the key in `config/params.py` WEBHOOK_PATHS for URL building; that map already sends CHKS to ELAS. Web orders are never posted to a restaurant app (OrdeloAgent ADR 0003); their customer steps are marked not applicable.
- **Authority.** The payload is a hint. The consumer reads the committed `delivery_failure` row and the owned order and thread before acting, so a forged or stale post does nothing. A case reference is optional; say that support has the case only when case creation is confirmed.
- **Consumer (RA-3).** Reuse the timeout helper’s identity and current-order checks only. Its unassigned/unpicked guards reject the incident’s post-pickup order. Use the authoritative terminal event even if the earlier pickup hook was missed. Look the thread up without creating one. In this order: write the released state for that exact order, answer `released`, then run the customer notice in the background as a factual system cue on triage. Release comes first because an agent turn does not fit in the sender’s 5 s timeout, and a failed notice must not hold the customer in delivery. Answer `not_retained` when the thread no longer holds this order. Never clear a replacement order.
- **Late events.** Every rider hook checks the order before writing state or sending. Reject only on positive evidence: the thread holds a different order, or that order is recorded completed or failed. If the thread simply has no order number, check the persisted order and continue, so a missed payment hook cannot cost the customer their confirmation code. This covers *later* assignment, pickup, arrival and completion callbacks for the old order. Reset `delivery_outcome` on new flows; retain an order-bound reference for later status questions.
- **Acknowledgement and recovery.** The sender repeats the post each minute until the consumer answers `not_retained`; `released` alone is not final. That one extra pass covers a `404`, a timeout, a cold wake, a restart after acknowledgement, and a running customer turn that overwrote the release. Repeats are safe because release is idempotent. Each notice is claimed in `delivery_failure` before it is sent, so it goes out at most once. A notice claimed but not finished after 5 minutes, or a release still pending after 10, alerts Overwatch once so a person can contact the customer or rider.
- **Rider side (OA-2).** The same sweep closes the exact rider thread for the dispatch, redraws the job card and refreshes the menu. It first runs the rider graph once with a factual cue so the model tells the rider; the thread closes even if that turn fails.
- **Completion notices.** `verify_customer_confirmation_code` today notifies the customer and the kitchen before the completion call. Move the ✅ mark, the `delivered` event and the kitchen notice after a `completed` result. On `already_completed` publish only the `delivered` event again (its key makes it idempotent). On `already_failed` send no notice and return the fact to the model.
- **Readers (OA-0/OA-2, RA-3, frontend).** Ship migrations for live status constraints, both instruction save/apply late rules, reminder and rider-thread/card cleanup, order_progress milestone/display/timeline, peer terminal lists and the frontend order-status page. Use a distinct terminal outcome; exclude it from new active-order work. Rider payout stays manual with Overwatch and is outside this work. Test a mixed-version rollout with the operator command disabled until every consumer can read the new state.

### 4.5 Assembly kit (candidate 4)

- `restaurant_agent_runtime.rest_agent.prompts.load_app_prompts(package: str) -> RestaurantPrompts` reads
  `rest_agent/prompts/*.md` from the app package (dine-in optional). Each app's `agent_recipe.py` shrinks to
  `PROMPTS = load_app_prompts(__package__)` and the existing `GRAPH_ADAPTER_FACTORY` line.
- `restaurant_agent_runtime.testing.app_contract`: a parametrised pytest kit (`assert_app_contract(app_module,
  identity, recipe)`) for SFCS, BNAT and ELAS covering: prompts load, every tool required by a node is callable on that node, `/healthz` and
  `/internal/activity` respond, routers mounted, reservation router only where configured, identity and selection
  are consistent. Retain exact runtime/client binding tests. The peer uses its own factory, health, identity, namespace and route-isolation tests. Its contract has no restaurant recipe or required `/internal/activity` route.
- `scripts/fly_deploy_env_secrets.sh --app {bnat|sfcs|elas|ordelo_agg}` replaces `apps/bnat/fly_deploy_env_secrets.sh`
  (moved, parameterised; it reads the same AWS secret names; never echoes values).
- `fly.toml` and `main.py` stay per app (they differ by name and by one flag).

### 4.6 Health and idle suspend (D14)

`apps/elas` already gets `/healthz` and `/internal/activity` from `create_restaurant_app`
(`web/app_factory.py:310,314`). RA-4’s restaurant contract proves both endpoints for SFCS, BNAT and ELAS. Idle suspend needs no app code: after the
switch, the owner adds the `elas-agent` row to OrdeloAgent `fly_config` (`ordelo_datamodels/platform/fly_config.sql`).
`fly_idle_suspend()` then suspends the Machine after 3600 s with no in-flight requests, jobs or agent runs, and
`auto_start_machines=true` wakes it on the next webhook. `ordelo_env` uses `health_path: /details` for `elas_agent`: legacy `elai` has no `/healthz`, and both the old and new app serve `/details`. OA-4 checks the time budget of each actual caller, distinguishing SQL `app_hook_post` from the one-attempt HTTP notifier. Exercise a cold wake and reconcile a lost terminal hook per §4.4. It also fixes the documented cron interval
mismatch (`fly_config.sql` says `*/15`, `docs/fly.io-deploy-guide.md:531` says `*/10`).

## 5. Code map

R = `packages/restaurant-agent-runtime/src/restaurant_agent_runtime`. Line numbers were checked on 21 Dec 2026 on `release/elas-fly` (restaurant-agents `a7bb617`, OrdeloAgent `b70fe19c`) and restaurant-frontend `dev`.
"WP" is the owning work package; "C" is the conductor.

### 5.1 Runtime: delivery agent and state

| File:line | Today | Change | WP |
|---|---|---|---|
| `R/rest_agent/agents/delivery.py:57` `_block_paid_order_change` | Blocks address edits after payment | Unchanged; reused by the new tool | RA-1 |
| `R/rest_agent/agents/delivery.py:83` `capture_delivery_address` | Saves a new address | Calls `delivery_address.address_changed` | RA-1 |
| `R/rest_agent/agents/delivery.py:144` `update_address_of_existing_user` | Sends the update-address link | Calls `address_changed` when the form result arrives; link text unchanged | RA-1 |
| `R/rest_agent/agents/delivery.py:203` `confirm_delivery_address` | Sends the card | Uses the projection; calls `record_card_sent` | RA-1 |
| `R/rest_agent/agents/delivery.py:266` `calculate_min_order_value` | No confirmation guard; select at ~285–297 drops `building_name`; overwrites address at ~340–345 | `require_confirmed` first; projection replaces the overwrite | RA-1 |
| `R/rest_agent/agents/delivery.py:805` `send_restaurant_menu_tool` | Checks the flag at ~810–815 | Uses `require_confirmed` | RA-1 |
| `R/rest_agent/agents/delivery.py:819-836` `delivery_tools` | Tool list | Adds `confirm_delivery_address_reply` (RA-1); conductor adds `order_support_tools(...)` at integration | RA-1, C |
| `R/rest_agent/agents/delivery.py:742-753` | Sends `DELIVERY_TIMEOUT_PENDING_MESSAGE` directly | Not changed by this plan; recorded as a follow-up against the no-scripted-replies rule | — |
| `R/rest_agent/agents/agent_harness.py:84` `AgentState` (`customer_address` :119, `is_delivery_address_confirmed` :120, `retain_thread` :132) | State | Adds optional pending-card identity/version, confirmed address version and order-scoped terminal facts, with legacy defaults | C in wave 0; RA-1 owns the rest of the file |
| `R/rest_agent/agents/agent_harness.py:312` `_last_turn_started_by_system_message`, :330 `update_customer`, :390 `_run_transfer_guards`, :415 `_transfer_check_retained_specialist_work`, :444 `transfer_to_triage` | Guards | Unchanged (D9 keeps the retained guard) | — |
| `R/rest_agent/agents/triage.py:416` `submit_restaurant_feedback`, :553 `triage_tools` | Triage only | Keep feedback on triage. Add the scoped refund-case action (D11); delivery-instruction tools stay on delivery | C |
| new `R/rest_agent/delivery_address.py` | — | Module of 4.1 and projection of 4.2 | RA-1 |
| `R/services/ordelo_service/datamodels/customer_master_pymodel.py:20` `CustomerMaster` (`building_name` :25) | Model | Source for the projection; unchanged | — |

### 5.2 Runtime: senders, callbacks, hooks

| File:line | Today | Change | WP |
|---|---|---|---|
| `R/rest_agent/agent_wa_senders.py:206` `confirm_delivery_address_wa` (reads `building` ~211) | Card | Takes the projected address | RA-1 |
| `R/rest_agent/agent_wa_senders.py:328` `send_update_address_wa` (link ~341–342) | Form link | Unchanged | — |
| `R/watomation/on_callback_handler.py:83` `delivery_address_confirmation` | Sets the flag on tap | `confirm(source="tap")` then graph run with system cue | RA-1 |
| `R/watomation/routers/order_event_hooks.py:337/345` `address_update` (synthetic message ~363–376) | Direct send + synthetic HumanMessage | `address_changed` + system cue; no direct send | RA-1 |
| `R/watomation/routers/order_event_hooks.py:45,114` takeaway locks; :169/178 `payment_complete`; :393 `takeaway_ready` | — | Preserve takeaway locks. Bind the delivery payment event to its order and thread | RA-1 (whole file) |
| `R/watomation/routers/rider_event_hooks.py:133` `rider-inflight`, :180/:216 code hooks, :250/:282 enter hooks, :320 `delivery-timedout`, :346 `wa-location-response`; :65 `_release_timedout_delivery_if_current` | Rider events | Implement §4.4 and guard late rider callbacks; replace the no-rider "refund has been issued" notice (§4.3) | RA-3 |
| `R/rest_agent/specialist_lifecycle.py:153` `retained_specialist_state`, :176 `released_specialist_state`, :215 `notify_release_and_optionally_terminate`; messages :33, :40 | Lifecycle | `failed_delivery` terminal path; no new fixed messages. Wave 0 adds the address-card reset keys. Keep the constants `refund_support.py` imports until the wave 1 merge removes them | C in wave 0, then RA-3 |
| `R/watomation/on_message_graph_handler.py:250-276` | Pre-model refund reply | Removed (D11) | RA-2 |
| `R/rest_agent/refund_support.py`; `tests/rest_agent/test_refund_support.py` | Regex + fixed replies | Deleted. The refund case replaces it; there is no refund lookup (D11) | RA-2 |
| `R/rest_agent/rider_location_support.py` | Model-routed rider location | Unchanged (D9, ADR-0036) | — |

### 5.3 Runtime: assembly

| File:line | Today | Change | WP |
|---|---|---|---|
| `R/rest_agent/prompts.py:7` `RestaurantPrompts` (`dinein` optional :20) | Dataclass | Adds `load_app_prompts(package)` | RA-4 |
| `R/rest_agent/agent_runner.py:83` `_build_graph` (`extra_tools_by_agent`), :287 `run_rest_graph_with_custom_msg`, :545–580 adapter constructor | Graph assembly | Use the address projection at new-thread initialisation (~:324–350) | RA-1 |
| `R/services/thread_management/graph_config.py` `get_config_for_recipient`; `R/rest_agent/agent_runner.py:516` `debug_state_values` | Every lookup, including the timeout guard’s read, goes through `get_or_create_thread` and creates a thread | Add a non-creating lookup over the existing `ThreadHandler.get_active_thread`, exposed on the graph adapter, for hooks | C in wave 0; used by RA-3 |
| `R/web/app_factory.py:26` `AgentBindings`, :254 `create_restaurant_app`, :267/378 `include_reservation_router`, :310 `/healthz`, :314 `/internal/activity`, routers :365–383 | App factory | Unchanged; covered by the contract kit | — |
| new `R/testing/app_contract.py` | — | Contract kit | RA-4 |
| `R/services/ordelo_service/ordelo_service.py:68` create-or-update-customer, :90 update-address, :136 restaurant-feedback, :164 wa-request-location | HTTP hooks to OrdeloAgent | Unchanged | — |
| `R/services/thread_management/thread_handler.py`, `thread_mgmnt.sql` | Thread table | Used by the cutover step (close open `ELAS` threads); no code change | C |

### 5.4 Apps

| Path | Today | Change | WP |
|---|---|---|---|
| `apps/{bnat,elas,sfcs}/src/*_agent/rest_agent/agent_recipe.py` | `PROMPT_DIR`, `PROMPTS = RestaurantPrompts(...)`, `GRAPH_ADAPTER_FACTORY` | `load_app_prompts(__package__)` | RA-4 |
| `apps/elas/src/elas_agent/identity.py:21` `IDENTITY`, :23 `RESTAURANT_SELECTION` (ELAS, CHKS), :63 `PRESENTATION` | Identity | Unchanged; the support tools read the allowed `rest_ref`s from it | — |
| `apps/elas/src/elas_agent/main.py` | `include_reservation_router=True` | Unchanged | — |
| `apps/{bnat,elas,sfcs}/src/*_agent/rest_agent/prompts/delivery_multiagent_prompt.md` (ELAS line 6: "When the address is confirmed…") | Prompts | Address-confirmation rule (D6), Escalation and instruction rules (D9, ported from `ordelo_agg/graph.py:242-305`), Failed Delivery cue, refund rule (D11) | RA-5 |
| `apps/*/src/*_agent/rest_agent/prompts/triage_agent_prompt.md` | Prompts | Refund rule (D11) | RA-5 |
| `apps/{bnat,elas,sfcs}/tests/test_*_agent_recipe.py`, `test_*_identity.py` | Per-app tests | Call the contract kit; keep app-specific asserts | RA-4 |
| `apps/bnat/fly_deploy_env_secrets.sh` | BNAT only | Moved to `scripts/fly_deploy_env_secrets.sh --app` | RA-4 |
| `apps/elas/fly.toml`, `apps/elas/DEPLOYMENT.md`; `scripts/deploy-agent.sh`, `scripts/run-agent.sh` (always port 3101) | Deploy | DEPLOYMENT.md gains the cutover runbook (section 9) | RA-4 |
| `apps/ordelo_agg/src/ordelo_wa_agent/support_tools.py` (`CATEGORIES` :26, `RESULTS` :27, `escalate` :38, `INSTRUCTION_RESULTS` :67, `update_instructions` :71, `rider_location` :127) | Peer support logic | `escalate` and `update_instructions` move to the runtime `order_support.core`; `rider_location` stays | RA-2 |
| `apps/ordelo_agg/src/ordelo_wa_agent/graph.py` (rules 242–305; tools :940, :953, :965; customer tools :987–988) | Peer graph | Imports from the runtime; behaviour unchanged | RA-2 |
| `apps/ordelo_agg/tests/test_support_{escalation,instructions,location,facts}.py` | Peer tests | Pure logic tests (`test_support_escalation.py`, `test_support_instructions.py`) move to `tests/rest_agent/order_support/`; `test_support_conversation.py`, `test_support_facts.py`, `test_support_location.py` and the subscription and graph tests stay | RA-2 |

### 5.5 OrdeloAgent (`/Users/basavaraj/bloop/OrdeloAgent`)

| File:line | Today | Change | WP |
|---|---|---|---|
| `ordelo_datamodels/notifications/ordelo_wa_support_case.sql` (`_recipients` :101, `_raise` :141, subscription check ~162–172, `_claim` :257, `_record` :309, `_close` :337, `_purge` :367, grants :385–389) | ORDELO_WA support cases | Extract shared internals; add `restaurant_support_raise(p_brands, p_recipient, p_order_number, p_category, p_summary)`; add `refused_delivery` to the RPC list (:159) and, by `ALTER TABLE`, to the installed CHECK (:69); grants for service role only | C (OA-0) |
| `ordelo_datamodels/ordering/rider_instruction_update.sql` (`rider_instruction_save` :117, guard ~136–156, `_claim` :241, `_apply` :299, `_mark_notified` :390, `_acknowledge` :423, grants :479–481) | Instruction updates | Add `restaurant_rider_instruction_save(...)` sharing internals | C (OA-0) |
| `ordelo_datamodels/delivery/*`, `ordelo_datamodels/dispatch/*` (`dispatch_complete_func.sql`, `job_assign_dispatch.sql`), `job_rider_pickup_alerts.sql` | Delivery state, reminders | `delivery_failure` table, `delivery_record_failed`, notice-claim RPCs, guarded `dispatch_complete_func`; reminders skip failed jobs. `ALTER` the installed CHECKs to allow `failed`: `delivery_dispatch_status_check`, `delivery_detail_status_check1`, `delivery_summary_status_check` | C (OA-0) |
| `ordelo/job_exit.py` (`Verdict` :12, `decide` :19, `verdict_for` :44, `refuse_after_pickup` :58) | Exit verdicts | Rider exit after pickup alerts operations. Only an explicit operator action records failure. Close the exact rider thread with a failure-specific outcome | OA-2 |
| `watomation/routers/delivery_hooks.py` (`capture_delivery_payment` :217 scheduled :605; `cancel_payment` :261; `post_rider_event_inflight` :367 posting "rider-inflight" ~384; `post_delivery_timedout` :388; `/delivery-timedout` :813) | Delivery hooks | Write back the capture result. Failed Delivery adds no route here (§4.4) | OA-3 |
| `ordelo/agents/rider_agent.py` (tools :1416–1441, `agent_node` :1453, `CANCEL_TAP_RE` :1482, `cancel_request` :1492, invoke :1506); `ordelo/agents/rider_agent_prompt.md:25` | Rider agent | A1: emit verify call for a bare 1–3 digit message on an unverified job (routing on `is_restaurant_confirmation_code_verified`, no DB call in `agent_node`); A2: an unrelated yes must not even open the cancel prompt | OA-1 |
| `utils_common/ordelo_wa/support.py`, `instructions.py`; `watomation/routers/customer_support_hooks.py` | Peer wrappers, alert tickets | Docstrings name the new RPCs' callers (runtime adapter); alert path unchanged | C |
| `config/params.py` (WEBHOOK_PATHS, alias resolution), `utils_common/notify/customer_notifier.py` (dispatch and sweep) | Unmapped events are skipped; attempted HTTP sends are not retried | Register the terminal route in `params.py`; leave the notifier unchanged | OA-2 |
| new `utils_common/notify/failed_delivery.py`; `watomation/routers/sweep_hooks.py` (`customer_outbox_sweep`) | — | `reconcile_failed_deliveries()` and its per-minute wake (§4.4) | OA-2 |
| `ordelo/agents/rider_agent.py:1193` `verify_customer_confirmation_code` (notices :1270–1274, completion :1282) | Notifies, then completes | Completes, then notifies on `completed` only | OA-2 |
| `ordelo_datamodels/notifications/order_progress.sql` and `ordelo_wa_progress.sql` | Web and peer projections recognize existing terminal states | Add failed status, reason, timeline and final milestone. Return `refund_pending`, never `refunded`, for a cancelled order that was charged (:208-218, :268); keep the header’s state list in step (D11). Guard later events and any location/hand-over actions on closed jobs | OA-0, RA-2 |
| `ordelo_datamodels/payment/payment_event.sql`, `record_payment_authorised.sql`, `job_payment_init_reconciler.sql`; `watomation/routers/takeaway_hooks.py` | Ledger and state readers | Record the WA capture outcome in `payment_event` (`capture_requested/succeeded/failed`; these kinds are allowed today but never written). Mark a TEST3100 capture as a test in the payload. Write the ledger row and the `payment_captured` customer event in one RPC. Do not change `food_order.payment_status`: OrdeloAgent ADR 0002 allows no new values | C (OA-0) for SQL, OA-3 for Python |
| `config/environments.yaml` (`elas_agent` :19–23, `bnat_agent` :30–34, `ordelo_agg_waba` :49) | Routing | Add an `elas_waba` webhook row (ELAS number's Meta callback, test `https://elas-agg-test.ordelo.app/`); ELAS and CHKS restaurant entries for mode switching (STRK, CRDO, CHAI, CRMS and BNAT exist today); `health_path: /details` on `elas_agent`; prod URL of `elas_agent` changed only at cutover | OA-4 |
| `ordelo_env/model.py:86` (`health_path` default `/healthz`) | — | Unchanged | — |
| `ordelo_datamodels/platform/fly_config.sql:270-271`; `docs/fly.io-deploy-guide.md:531` | Idle suspend | Fix the cron interval mismatch; document the `elas-agent` row | OA-4 |
| `.claude/skills/verify-test-order-local-setup/SKILL.md` + `scripts/` | STRK and ORDELO_WA only | New section "Restaurant WhatsApp agent (ELAS)" (section 8 of this plan) | OA-4 |
| `docs/to-do.md` | Incident item | Record D18 on the universal-codes item (the codes stay; the missing attempt limit is a separate item). Record D11 on "Post-delivery refund has no evidence source": refunds stay manual and no evidence source is planned. Close the rider-code subitem on OA-1 acceptance; close the overall incident only after the remaining work and gates pass | C |

#### Every reader that must learn `failed`

These use a fixed status list without `failed`. Some are already protected because the failure removes the in-flight row; those need a test and the right wording. OA-0 changes the SQL and OA-2 the Python, each with a test. Rider payout stays out of scope: a failed job will not appear in the completed-jobs or payout reports.

| Reader | What happens with `failed` if nothing changes | WP |
|---|---|---|
| `ordering/order_closed_at.sql:82` | The order never gets a closed time | OA-0 |
| `restaurant_admin/customer_contact_reveal.sql:143`, `ordering/customer_contact.sql:172` | The restaurant could still reveal the customer's phone; the rider side already closes, add a test | OA-0 |
| `restaurant_admin/restaurant_ready_adjust_notices.sql:206,229,331,597` | Notices stop once the in-flight row is gone; the kitchen receipt (:597) shows the wrong stage | OA-0 |
| `dispatch/rider_offer_alert.sql:109,180,201` | The offer closes, but with the generic reason "gone" | OA-0 |
| `dispatch/job_rider_pickup_alerts.sql`, `rider_location/wa_location.sql:280`, `rider_location/ordelo_wa_rider_location.sql:211,315` | Already require `pickedup`; add a test only | OA-0 |
| `ordering/rider_instruction_update.sql:168,176,347,355` | Notes are still saved and applied | OA-0 |
| `notifications/order_progress.sql`, `ordelo_wa_progress.sql:360,411,601,789` | The status falls back to an earlier stage such as "looking for a rider" | OA-0 |
| `ordelo/job_exit.py:24` `decide` | `UNKNOWN`, so the rider cannot close the job | OA-2 |
| `ordelo/rider_messaging/job_card.py:124` `phase_of` | The card shows "assigned" | OA-2 |
| `ordelo/delivery_progress.py:31`, `ordelo/dispatch_actions.py:157`, `ordelo/agent_app_handlers.py:287` | Blocked by the missing in-flight row or ignored without a message; add tests and the right answer | OA-2 |
| `watomation/on_callback_wa_handler.py:164,193`, `channels/telegram/rider/jobs.py:161` | Blocked by the in-flight check, but the rider is told "not assigned" instead of "expired" | OA-2 |
| `channels/telegram/rest_admin/receipts/model.py:571`, `utils_common/web_ordering/customer_order_view.py:72` | The kitchen receipt waits for delivery; the page loses the dispatch | OA-2 |
| `apps/ordelo_agg/src/ordelo_wa_agent/` (`progress.py`, `graph.py`) | The peer has no wording facts for a failed order | RA-2 |

### 5.6 restaurant-frontend (`/Users/basavaraj/bloop/restaurant-frontend`)

| File:line | Today | Change | WP |
|---|---|---|---|
| `config/whatsapp.ts:6` ELAS `ADDRESS_UPDATE_COMPLETE: 'https://wa.me/message/ZKY7RBA5RLWRO1'`; :11 SFCS; :16 BNAT | Short links with prefill set in Meta | `https://wa.me/<business number>` with no `text=` (numbers supplied by the owner) | FE-1 |
| `app/address-update/page.tsx` ~129–146 "Take Me To Whatsapp" | Success button | Unchanged apart from the link source; the payment link is unchanged | FE-1 |
| `config/restaurants.ts`, `app/api/checkout/route.ts` | CHKS already has its own frontend menu and checkout brand | Exercise CHKS menu → order → support through ELAS. Verify the address return opens the shared WABA | FE-1 |
| `lib/web/types.ts`, `lib/web/status.ts`, `components/order-status/` and their tests | Order page maps known progress states to text, timeline and stage | Render Failed Delivery as terminal for WhatsApp/web tracking and stop active-delivery prompts. Show the payment state as it is (`Charged`); do not route `failed` through `cancelledPaymentNote`, which is for cancelled orders. Reword `refund_pending` and treat `refunded` the same way (§4.3) | FE-2 |

### 5.7 Tests

New tests go into the default suite (`tests/rest_agent/...`, `apps/*/tests`). `tests/legacy_contract/` is excluded by
default (AGENTS.md) and is not the home for new tests, though RA-1 updates
`tests/legacy_contract/rest_agent/test_delivery_agent.py`, `test_agent_wa_senders.py`,
`tests/legacy_contract/watomation/test_on_callback_handler.py` and
`tests/legacy_contract/watomation/routers/test_order_event_hooks.py` where they assert the old behaviour.
`tests/rest_agent/test_graph_contract.py`, `tests/test_activity.py` and `tests/test_healthz.py` must stay green.

## 6. Cross-repo order

1. Prepare backward-compatible OA-0 migrations and run G1 on a database upgraded from the current schema and on a clean database. Check grants, result shapes, installed constraints and old data. Regenerate the database guide and run drift checks. Old consumers must continue to work before the first failed event.
2. Deploy schema and readers first, including the frontend, peer, restaurant runtimes and recovery path. Pin SFCS, BNAT and ELAS to the same restaurant-agents commit and lockfile. Deploy the peer from that revision for its shared support changes and verify its own contracts.
3. Exercise a terminal receipt and recovery on every routed app before enabling the operator command. An unready consumer or a 404 blocks activation for its routed orders. A committed failure is reconciled per §4.4. Keep rollback readers compatible with any failed rows already written.
4. FE-1 can ship independently once the business-number links are verified. FE-2 (status rendering) must ship before operator activation. OA-3 can ship independently of operator activation, but only after the OA-0 `order_progress` change and the new page and peer wording (D11): once WhatsApp captures are recorded, a cancelled order that was charged would otherwise read "refunded".

## 7. Implementation by pi-rex workers

### 7.1 Worker setup

- Harness: Pi with the ChatGPT subscription (`openai-codex` provider, OAuth). Model `openai-codex/gpt-6.1-terra` at
  `--thinking medium` (fallback `openai-codex/gpt-5.6-terra` at medium). The conductor checks `pi auth check` and the
  live model list at launch and records the observed model and effort per attempt. Stop and report if billing
  would leave the subscription.
- Rex: one session labelled `elas-move-impl`. One pane per worker via `rex split ... --keep-open --label <task_id>`
  running `scripts/run_worker.sh <task_id> <run_dir> -- pi --model openai-codex/gpt-6.1-terra --thinking medium
  --tools +codemode --session-id <task_id> --print @<brief> "Complete the assignment in the attached brief."`
  (pi-rex `references/workers.md`). Use the CLI at `~/.local/bin/rex`.
- Run directories live in the session scratchpad, one per attempt. Each holds `brief.md`, `stdout.txt`,
  `stderr.txt`, `exit` and the worker's `report.md`. Briefs carry no secrets, phone numbers or codes.
- Checkouts: an integration branch `feature/elas-move-delivery-support` in each repo, cut from `release/elas-fly` in restaurant-agents and OrdeloAgent (that branch is `dev` plus one docs commit) and from `dev` in restaurant-frontend. Each worker gets its own git
  worktree branched from it (`../restaurant-agents-wt/<task_id>`), so tests never collide. The conductor merges
  worktrees in wave order and resolves conflicts. The three projects are separate Git repositories on this machine and `~/bloop` is not one, so worktrees are per repository.
- Workers do not commit to the integration branch, push, deploy, apply SQL, change `ordelo_env` routing or send
  WhatsApp or Telegram messages. They edit only the files their package owns, run the listed tests, and write
  `report.md` with: status (done, partial or blocked), changes with file:line, tests run with results, and open
  questions.
- Conductor-owned: all SQL in OrdeloAgent (OA-0), the `delivery_tools` and `triage_tools` wiring lines, merges,
  `uv.lock`, ADR and glossary edits, and every live step (sections 8–9).

### 7.2 Brief template (one per package)

```
Task <id>. Repo <path>, worktree <path>, branch <name>.
Read first: this plan (sections 1, 3, 4.x, 5.x), CONSTITUTION.md, AGENTS.md, ADRs <list>, glossary terms <list>.
Objective: <one paragraph>.
You own (may edit): <files>. Read-only: everything else.
Interface you must provide: <signatures>. Interface you may rely on: <signatures from other packages>.
Rules: the model writes every reply (no fixed reply text, no intent regex); tools guard state and return
ToolMessages; Supabase calls in async code go through asyncio.to_thread; never print secrets, phone numbers or codes.
Acceptance: <bullets>. Run: uv run ruff check . ; uv run pytest <scopes> ; git diff --check.
Write report.md in <run_dir> (status, changes with file:line, tests and results, open questions).
```

### 7.3 Waves and packages

**Before wave 0: `ordelo_stack` on local (D20).** Run `python -m ordelo_env status ordelo_stack`, then `plan` and `apply --to test`, one service per call. Name the five services below; do not apply the alias, which includes the Ordelo chat.

- State on 21 Dec 2026, 10:27 UTC: `ordelo_api`, `restaurant_frontend`, `telegram_rider`, `telegram_rest_admin` and `ordelo-backend` are on local. This step is done. `ordelo_wa_api` and `ordelo_agg_waba` stay on prod, because 3101 is kept for the ELAS app (D20).
- **All restaurants' live traffic now runs on this machine**, not only ELAS. Keep the services, the tunnel and the machine up.
- The local services reload on save, so the checkouts they run from (`~/bloop/OrdeloAgent` and `~/bloop/restaurant-frontend`) are live. Workers and the conductor work only in worktrees, the integration branch included. Move a served checkout to the integration branch only after G0 and G1 pass and the SQL is applied.
- Return to prod with `apply --to prod ordelo_stack` only after the deployed-code gate passes (`verify-test-order-local-setup`, section 8).

**Wave 0 (conductor):** carry the approved D11 contract and the payout exclusion into the briefs; agree the order/brand binding, optional card and confirmed versions, receipt key and terminal-state compatibility in §§4.1–4.4 on the integration branch; then create branches and worktrees; write OA-0
SQL with `tests/sql` coverage and run it on the throwaway database (`ordelo-sql-test-db` skill). There is no test project: local and live share the production database, so apply the SQL there only after G1 passes, only with the owner's approval, and only in a form the running code still works with. Assign SQL writes to OA-0 and the corresponding producer/consumer integration tests to each package in §5. Bind both terminal outcomes to one transaction contract in the briefs.

Wave 0 also makes every edit that two wave 1 workers would otherwise share, so each file then has one owner: the new `AgentState` fields; the address-card reset keys in `released_specialist_state`; the non-creating thread lookup in `graph_config.py` and on the graph adapter; and the shared `delivery-failed` JSON fixture. The ELAS WABA was checked on 21 Dec 2026 (read-only): it holds one phone number, ELAS, and one app subscription, whose callback is `https://elas-agg.ordelo.app/`. Changing it for the ELAS run redirects no other number. Check again just before G2 (§8.1).

**Wave 1 (parallel):**

| WP | Repo | Owns | Acceptance |
|---|---|---|---|
| RA-1 Address confirmation | restaurant-agents | `R/rest_agent/delivery_address.py` (new), `R/rest_agent/agents/delivery.py`, `R/rest_agent/agents/agent_harness.py`, `R/rest_agent/agent_wa_senders.py`, `R/watomation/on_callback_handler.py`, `R/watomation/routers/order_event_hooks.py`, `R/rest_agent/agent_runner.py` (new-thread seed), tests for these | All §4.1 interleavings and compatibility cases; `calculate_min_order_value` and menu refuse when unconfirmed (no DB call, asserted); tap and typed paths share `confirm`; address-update hook sends nothing directly and runs the graph with a SystemMessage; card shows `building_name`; also run explicitly (excluded from the default suite): `uv run pytest tests/legacy_contract/rest_agent/test_delivery_agent.py tests/legacy_contract/rest_agent/test_agent_wa_senders.py tests/legacy_contract/watomation/test_on_callback_handler.py tests/legacy_contract/watomation/routers/test_order_event_hooks.py` |
| RA-2 Order support | restaurant-agents | `R/rest_agent/order_support/` (new), `R/watomation/on_message_graph_handler.py` (refund branch), `R/rest_agent/refund_support.py` (delete), `apps/ordelo_agg/src/ordelo_wa_agent/{support_tools,graph,progress}.py`, moved tests | Every outcome of both RPC families covered with fakes that mimic the RPC shapes; `rest_ref` outside the app is `no_access`; model-supplied order numbers are ignored; `ordelo_agg` tests otherwise unchanged in behaviour; `ordelo_agg` payment wording and refund rule updated per §4.3; every affected node can raise a refund case and sends one reply per turn; "notified" appears only after a case result that supports it |
| RA-3 Failed Delivery (runtime) | restaurant-agents | `R/watomation/routers/rider_event_hooks.py`, `R/rest_agent/specialist_lifecycle.py`, tests | §4.4 including restart/reconciliation, late pickup and duplicate delivery; guard by exact order/thread; release despite notification failure |
| RA-4 Assembly kit | restaurant-agents | `R/rest_agent/prompts.py`, `R/testing/` (new), `apps/*/src/*_agent/rest_agent/agent_recipe.py`, `apps/*/tests/test_*_{agent_recipe,identity}.py`, `scripts/fly_deploy_env_secrets.sh`, `apps/bnat/fly_deploy_env_secrets.sh` (remove), `apps/elas/DEPLOYMENT.md` | Three restaurant apps pass the restaurant kit; the peer passes its own health/identity/namespace suite; app startup smoke (`uv run python -c "import elas_agent.main"` etc.) |
| OA-1 Rider code and cancel | OrdeloAgent | `ordelo/agents/rider_agent.py`, `ordelo/agents/rider_agent_prompt.md`, its tests | A bare 1–3 digit message on an unverified job always yields a verify tool call (including with notification turns in history); an unrelated typed yes never opens confirmation or cancels; trusted taps retain precedence. Replay a redacted fixture from the incident with fake tools on both rider channels. Verify current order/dispatch, phase, wrong code, missing/old state, prior notification turns and pending confirmation. Leave the 77 and 44 checks in the tools as they are (D18). A bare 77 or 44 takes the same automatic route as any other number, so it works as reliably as a real code; test both. Add no new phase rule: a bare 44 before pickup simply goes to the restaurant check and fails there, as now. S7 uses the job’s real code |
| FE-1 Address link | restaurant-frontend | `config/whatsapp.ts`, `app/address-update/page.tsx` if needed | Links open the right chat with no prefill; frontend vitest green (`NODE_OPTIONS=--no-experimental-webstorage`) |

**Wave 1 merge (conductor):** merge RA-1 to RA-4, OA-1 and FE-1. Register the two restaurant support tools on delivery only. Wire the D11 refund-case action on every other reachable specialist per §4.3 and test the bound tools per node. Run G0. RA-5’s contract check depends on this wiring, including that action. Exercise `no_access`, an unresolved prior order and a repeated request in triage.

**Wave 2 (after the wave 1 merge):**

| WP | Repo | Owns | Acceptance |
|---|---|---|---|
| RA-5 Prompts | restaurant-agents | the three restaurant apps’ delivery, triage and affected takeaway/dine-in prompts | Rules for D6, D9, D11 and Failed Delivery in all three apps; every tool named exists (contract kit); no fixed reply text in prompts beyond facts |
| OA-2 Failed Delivery (OrdeloAgent) | OrdeloAgent | `ordelo/job_exit.py`, `ordelo/agents/rider_agent.py` (completion order), `utils_common/notify/failed_delivery.py` (new), `watomation/routers/sweep_hooks.py`, `config/params.py`, the Python readers in §5.5, operator workflow and tests | Operator-only transition, exact rider thread closed even if notification fails, completion notifications gated on winning the transition, notifier routing and replay per §4.4; reminders stop |
| OA-3 Capture record (A5) | OrdeloAgent | `watomation/routers/delivery_hooks.py` (capture path, and the Overwatch no-rider notice), readers of `requires_capture`, tests | At rider acceptance, record the request and confirmed result against the same order/payment. Use an operation key for the order/payment across repeated rider-acceptance events. Confirm the provider’s idempotency or status-lookup contract; if unavailable, queue ambiguous results for operations reconciliation before any repeat capture. Test duplicate acceptance/redispatch, decline, ambiguous outcome, test simulation, and existing web capture/projection. Record the `payment_event` row and the `payment_captured` event in one DB transaction so order_progress sees it; leave `food_order.payment_status` alone (ADR 0002). When no rider is found for an order already charged, the Overwatch notice says so and that a manual refund is due, instead of "release queued"; nothing refunds automatically |
| FE-2 Failed Delivery status | restaurant-frontend | Order status types, presentation and fixtures (§5.6) | A failed job on the order page is terminal and still shows the independent payment status. The page never says a refund was made or is under way (§4.3). Keep existing completed, cancelled and pending views green |

OA-2 and OA-3 no longer share a file (`delivery_hooks.py` belongs to OA-3), so they can run in parallel.

**Wave 3:**

| WP | Repo | Owns | Acceptance |
|---|---|---|---|
| OA-4 Ops and verification kit | OrdeloAgent | `config/environments.yaml` (new rows only), `.claude/skills/verify-test-order-local-setup/` (new section and helpers), `docs/fly.io-deploy-guide.md`, `ordelo_datamodels/platform/fly_config.sql` (comment or cron fix, SQL applied by C) | `python -m ordelo_env status` lists the ELAS rows; the skill section runs end to end in a dry run |
| DOC-1 Docs | restaurant-agents | `docs/domain/platform-domain-model.md`, `docs/multi_agent_system.md`, `docs/delivery_whatsapp_agent.md`, `docs/webhook_endpoints.md`, `docs/ordelo_whatsapp_support.md`, `docs/onboarding-new-fly-app.md` | Docs describe the shipped behaviour; ADR-0018 gets the D11 "Amended by" note (conductor) |

**Integration (conductor):** merge waves 2 and 3; run G0–G1 again; then G2 with the owner.

## 8. Testing gates

| Gate | What | Pass |
|---|---|---|
| G0 Offline | restaurant-agents: `uv sync --all-packages`, `uv run ruff check .`, `uv run pytest`, `git diff --check`, startup import of all four apps. OrdeloAgent: `ruff check .`, `pytest`. Frontend: vitest | All green using fake settings, clients and providers for offline startup; the CHKS and peer tool contracts run in the default suite |
| G1 SQL | OrdeloAgent `tests/sql` for OA-0 on the throwaway database; then applied to the shared production database with the owner's approval; `drift_check.py` clean apart from known local limits | Green |
| G2 Local live | The verification loop below, ELAS on the test host | All scenarios pass; the callback, app URL, modes and threads are restored and read back |
| G3 Fly | Stage the release with production traffic still on legacy. Verify identity, revision, health and idle activity; cold-wake via a representative test hook, check durable receipt and resulting state, then rehearse recovery on an interrupted attempt | Pass |
| G4 Switch | Owner switch (§9), coordinated app checks, then an ELAS canary through a recorded terminal outcome | Pass, rollback ready |

**Required offline and SQL regressions.** G0 exercises old/new card interleavings and legacy checkpoints (§4.1), CHKS versus canonical ELAS and the peer’s no-order/multiple-order cases (§4.3), and a refund request after release without guessing a previous order. It also checks that no path can say "refunded" (§4.3). G1 races failure against completion, both orders of arrival, and repeats operator submissions. Interrupt the terminal pipeline before receipt, after ACK and during notification; reconcile state without a second customer send. Deliver late pickup, old-order completion and a saved rider instruction after failure. Assert that a replacement order stays active, the rider thread/Overwatch case are truthful and both the order page and peer report the same terminal state. Use test doubles or a throwaway database for these cases.

### 8.1 New section for `verify-test-order-local-setup` (OA-4 writes it)

"Restaurant WhatsApp agent (ELAS)". Facts the section must state:
- Local port: `scripts/run-agent.sh --app <app>` always binds 3101. ELAS, BNAT and the ORDELO_WA peer all share it.
  The Cloudflare tunnel maps both `elas-agg-test.ordelo.app` and `rest-agent-test.ordelo.app` (the BNAT and peer test
  URL) to `localhost:3101`. One app runs at a time and is restarted per app; the section says how to switch.
- SFCS: use the existing shared test host sequentially for S11. Configure its test destination for the run, verify /identity says SFCS and verify both inbound WhatsApp and Ordelo-to-app hooks. Restore the observed mappings before starting BNAT or the peer. A dedicated ingress is needed only for simultaneous testing or if the shared route cannot be isolated. A green /healthz alone cannot identify the app serving 3101.
- On the owner's source machine, verify current tunnel ingress and the actual identities at both ends. CHKS uses the canonical ELAS row, so it follows ELAS to the local app. Verify CHKS admin/rider routing and order brand with a fixture. The frontend has a CHKS config entry; menu data, callback registration, WABA display number, secret presence and deployed behavior still need verification. The shared presence of these paths in Git is insufficient for G2.
- **ELAS run (D17).** ELAS has one WhatsApp account, the live one. During the run every message to it reaches the laptop, real customers included, and the local app shares the live threads. The owner picks a quiet time and starts the switch. The run is also the rehearsal of §9 and uses its drain and thread steps:
  1. Record the current callback, `ELAS_APP_URL`, `ordelo_wa_api`, `ordelo_agg_waba` and BNAT routes and the ELAS and CHKS modes. Check that the BNAT and Ordelo chat routes are on their prod hosts: they share port 3101, so a route left on test would land in the ELAS app.
  2. Check that ELAS and CHKS have no order in progress (§9 step 2), then set both to `test` mode with `ordelo_env` (D19). Customers can still chat, but no real order is accepted for either brand on any channel, web included, until the mode is restored.
  3. Start the app from `restaurant-agents`, with the tunnel running:

     ```bash
     uv run --package elas-agent uvicorn elas_agent.main:app \
       --host 127.0.0.1 --port 3101 --reload
     ```

     `scripts/run-agent.sh --app elas` does the same and loads `.env`. `https://elas-agg-test.ordelo.app/identity` must answer ELAS.
  4. Close the open ELAS threads (§9 step 3; the owner approves the previewed count), because the new graph cannot safely load threads written by the old one. Do it immediately before step 5 and check again right after, since a message in between opens a new legacy thread.
  5. Switch `ELAS_APP_URL` (`elas_agent`) and the ELAS callback (`elas_waba`) to `https://elas-agg-test.ordelo.app`, and read both back. Send one message and one hook to prove both directions. Avoid saving code mid-turn: `--reload` restarts the app.
  6. Run the scenarios. Afterwards finish every test order, close the threads the new app opened (same preview and approval), and restore the callback, app URL, routes and modes. Read them back, and confirm that a fresh message gets a legacy reply. Restore on every exit, including a failed run.

  Verify the peer’s side of S6, S9 and the refund wording in its own short run on 3101 after the ELAS run ends, and return its two routes to prod; the order data is already in the database.
- For simulated payment, confirm the sender, exact test order, brand, TEST3100 configuration and payment backend before running S5. The current simulator chooses the sender’s latest order; restaurant mode alone does not scope that lookup. Bind simulation to an eligible test order for the active app before shared-traffic use. Verify that a different brand or live order stays untouched in offline tests. Recover the original routes and modes on every exit and prove effective values by read-back.

- The chat: WhatsApp Web tab in the `10hith` Chrome profile (`wa_chat.py`), the kitchen and rider in Telegram Web
  (existing sections 4–5), evidence via `db_evidence.py` and `scripts/thread_messages.py` (database-operations skill).
  Keep phone numbers and codes out of reports.

Scenarios (each with chat, thread and database evidence):

| # | Scenario | Expected |
|---|---|---|
| S1 | New customer: delivery, address form, back to WhatsApp via the link | Chat opens with no prefill; the model sends a fresh card with `building_name` |
| S2 | Type "ok" to the card | Not a confirmation; the model asks again in its own words |
| S3 | Type "yes" to the card | Model calls `confirm_delivery_address_reply`; outcome confirmed; menu offered |
| S4 | Tap Yes, then change the address; then tap Yes and Update on the old card | Confirmation reset; the old card changes nothing; minimum-order and menu refuse until the new card is confirmed |
| S5 | Pay, rider accepts, customer sends floor and entry notes | `update_delivery_instructions` succeeds; the rider sees the note in Telegram |
| S6 | Mid-delivery "I want a refund", then "any news on my refund?" | One `refund_request` case and an Overwatch alert. Each reply says the customer service team has been notified and will be in touch; no refund or reply time is promised |
| S6b | Refund request mixed with another question; after a no-rider cancellation; after the order has ended; for an unknown order; with the case service failing (offline) | No money moves; one model-written reply per turn. "Notified" only when the case result supports it; nothing says a refund was made |
| S7 | Rider sends the bare restaurant code; on a second test job, 77 and later 44 | Verify tool called at once; code accepted |
| S8 | Rider types "Yes" to a non-cancel question | No cancellation prompt or cancel action. A genuine cancel request still opens the buttons; unrelated text with a pending button clears it |
| S9 | Operator records a Failed Delivery after pickup, with and without a Support Case | Dispatch, detail and summary agree; no in-flight job, reminder or stale action; exact rider thread closes, customer releases, page/peer report failure. Customer copy reflects actual case evidence. Check the operator audit and absence of further reminders |
| S10 | Wings and Things (CHKS) selection; Elai dine-in reservation | Unchanged behaviour; support tools accept the CHKS order |
| S11 | SFCS and BNAT smoke (one order each, S3 + S6) | Same behaviour in both apps |

## 9. Cutover runbook (owner-run; stage at G3, switch after G3 passes)

1. **Stage once.** Capture the known-good revisions for each affected app, operational settings, actual WABA subscription override and dependent routes. Record how to restore each, including an originally unset override. Set secrets and deploy ELAS for G3 before changing traffic; promote the exact tested artifact. Verify the canonical ELAS and CHKS hooks, current frontend menu, all three restaurant revisions and the peer version. Keep the new operator command inactive until §6 passes.
2. **Drain both brands.** Fence new order starts and inbound delivery to the retiring graph, or use a controlled routing/maintenance handoff that preserves queued inbound messages. Verify no active ELAS/CHKS dispatch, unpaid checkout that can still become paid, uncollected takeaway, unhandled payment callback, pending hook or graph run can reopen the old flow. Use order, dispatch, thread and queue evidence. If an outstanding order cannot be drained, keep it on its owning graph or postpone the switch.
3. **Close the exact legacy set.** With the ingress barrier in place, preview active threads in the ELAS namespace (both brands). Record thread IDs privately and expected count; the owner approves the exact statement/count per ADR-0037. Abort on count drift. Close and verify that set, then apply the backend URL, AWS setting and actual Meta subscription override. Verify read-back including any lookup-cache reset. Keep ingress fenced if only part of the switch succeeds.
4. **Canary and observation.** Verify /identity and the released revision on each route. Resume ingress. A fresh ELAS canary runs from address confirmation through order support and a terminal outcome. Check the new thread ID, customer/rider messages and database outcome, plus CHKS order/route and SFCS/BNAT health. Check terminal receipts and unresolved payment/notification work. Enable idle suspend only after G3 cold-wake/recovery evidence. Retain legacy for 48 hours and retire it only after a clean reconciliation.
5. **Rollback.** Fence new ingress again. Route or drain any in-flight canary or paid orders on the graph that owns them. Enumerate and close new-graph ELAS threads once drained, with the same preview/count check, before legacy accepts messages. Restore the captured backend/AWS/Meta settings and caches, verify effective routing and a fresh legacy thread, then reopen ingress. Disable new Failed Delivery recordings, keep readers/reconciliation for already-committed failures and restore coordinated restaurant revisions per the constitution. Verify the peer’s compatible revision. Rollback is incomplete while a customer, payment or terminal event has no owning consumer.

## 10. Review findings and decisions (21 Dec 2026)

The review used the tracked source snapshot. External configuration, database contents and live provider behavior still require the named gates.

| Priority | Finding and source | Decision or acceptance |
|---|---|---|
| Release blocker | Cancellation is not proof of refund. The timeout producer accepts a non-null cancel result, including the simulation skip, and the incident records that cancellation only releases an authorisation. [Producer](../../OrdeloAgent/watomation/routers/delivery_hooks.py) · [Incident, F6](../../OrdeloAgent/plans/2026-12-20-elas-bcfr-20-incident-fixes.md) | D11 (§4.3): no agent reports refund status. The model raises the case and says the customer service team will be in touch. |
| Release blocker | The completion RPC writes completed by dispatch ID, and the rider already notifies the customer and kitchen before that RPC. A late completion can both overwrite and announce the wrong outcome. [Completion SQL](../../OrdeloAgent/ordelo_datamodels/dispatch/dispatch_complete_func.sql) · [Rider completion](../../OrdeloAgent/ordelo/agents/rider_agent.py) | OA-0/OA-2 move success notifications after the guarded, committed transition. Publish the delivered event and notify the customer and kitchen only after a successful completion commit. |
| Release blocker | The notifier skips unknown hooks and never retries attempted sends. The timeout consumer rejects picked-up jobs. Other rider hooks write by recipient without the same current-order check. [Notifier](../../OrdeloAgent/utils_common/notify/customer_notifier.py) · [Rider hooks](../packages/restaurant-agent-runtime/src/restaurant_agent_runtime/watomation/routers/rider_event_hooks.py) | Route registration, authoritative event, durable receipt/reconciliation and late-event tests in §§4.4, 6 and 8. |
| High | Capture returns the provider response; only web orders currently publish the capture event that the progress projection reads. A provider success followed by a local write failure leaves the charge ambiguous. [Capture handler](../../OrdeloAgent/watomation/routers/delivery_hooks.py) · [Payment ledger](../../OrdeloAgent/ordelo_datamodels/payment/payment_event.sql) | OA-3 records WA capture evidence, distinguishes unknown from declined, and reconciles duplicate or interrupted requests. A simulated payment cannot establish a live charge or refund. |
| High | Address buttons identify the action/answer and recipient but not the card. The pricing path subsequently rereads the customer row. [Card sender](../packages/restaurant-agent-runtime/src/restaurant_agent_runtime/rest_agent/agent_wa_senders.py) · [Delivery tools](../packages/restaurant-agent-runtime/src/restaurant_agent_runtime/rest_agent/agents/delivery.py) | Bind the exact card and priced address version, plus reset and older-checkpoint behavior (§4.1). |
| High | The graph distinguishes app identity from brand selection. CHKS has a distinct menu/order brand and shares ELAS hook routing. [AgentState](../packages/restaurant-agent-runtime/src/restaurant_agent_runtime/rest_agent/agents/agent_harness.py) · [Route aliases](../../OrdeloAgent/config/params.py) | Authorize from the persisted order and inbound sender. Restrict case/instruction tools to retained restaurant delivery; preserve peer subscription behavior (§4.3). |
| High | Failure is missing from terminal readers, instruction cutoffs and the completed-only payout report. [Progress SQL](../../OrdeloAgent/ordelo_datamodels/notifications/order_progress.sql) · [Instruction guards](../../OrdeloAgent/ordelo_datamodels/ordering/rider_instruction_update.sql) · [Payout SQL](../../OrdeloAgent/ordelo_datamodels/admin_dashboard/get_rider_payout_report.sql) | Extend order-progress and instruction readers before activation. **Owner decision:** rider pay remains manual with Overwatch. Payout policy, reports, workflows and calculations are outside this implementation. |
| High | Quiet-window routing and a route-only rollback can expose incompatible checkpoints in either direction. The callback writer targets the WABA subscription. [Thread lookup](../packages/restaurant-agent-runtime/src/restaurant_agent_runtime/services/thread_management/graph_config.py) · [Callback adapter](../../OrdeloAgent/ordelo_env/adapters/waba_webhook.py) | ELAS has no separate account, so the live run uses the real one (D17). Rehearse the handoff and its reverse; restore observed values before resuming ingress (§§8–9). |
| Test gap | The incident opened cancellation buttons. S8 could pass even with the original bug. The peer also lacks a restaurant recipe and the restaurant activity contract. [Incident](../../OrdeloAgent/plans/2026-12-20-elas-bcfr-20-incident-fixes.md) · [Peer factory](../apps/ordelo_agg/src/ordelo_wa_agent/app.py) | Assert the absence of the spurious prompt and keep separate composition contracts for restaurant apps and the peer. |

### 10.1 Added by the follow-up code check (21 Dec 2026)

The completion race, notifier, timeout guard, address card, brand and capture findings above were checked in the source and hold. Live settings, Meta routing and database contents were not checked. The check added these.

| Finding | Change |
|---|---|
| A state write made by a hook during a graph turn can be overwritten when the turn saves (read from the code and how LangGraph saves checkpoints; not reproduced, so RA-1 and RA-3 each write a test for it) | Address checks compare against the customer row at every use; the terminal release is repeated until confirmed (§§4.1, 4.4) |
| Every thread lookup creates a thread, including the timeout guard’s read | Non-creating lookup in wave 0 (§5.3) |
| About a dozen more readers do not know `failed`, among them the audited phone reveal and the rider’s job exit | Reader table in §5.5 |
| Three installed status CHECKs reject `failed` | `ALTER TABLE` in OA-0 (§5.5) |
| `order_progress` reports `refunded` for any order both released and captured, and the page and the peer say so to the customer; nothing in the code writes refund evidence | `refunded` is retired everywhere (D11, §4.3) |
| The no-rider notice tells the customer "Your refund has been issued" when only the hold was released | Replaced by a factual cue (§4.3) |
| The rider tools accept 77 and 44 on every order, and D15 would send any bare 77 straight to the check | Kept (D18); same route as any other code |
| Updating `food_order` on capture would break OrdeloAgent ADR 0002 | Capture is recorded in `payment_event` only (§5.5) |
| `agent_runner.py`, `specialist_lifecycle.py` and `order_event_hooks.py` each had two or three wave 1 owners | Shared edits moved to wave 0 (§7.3) |

### 10.2 Owner's answers (21 Dec 2026)

| # | Question | Answer | Effect |
|---|---|---|---|
| Q1 | Should the order page and the Ordelo chat say "refunded" only with refund evidence? | Refunded is not a state an agent can query, because refunds are manual. The agent says our customer service team has been notified of the refund request and will be in touch | D11 rewritten; the refund lookup is dropped; `refunded` is retired on the page and in the Ordelo chat (§4.3) |
| Q2 | Should operations record each manual refund through an audited command? | As Q1 | No command, no refund records |
| Q3 | Should the live ELAS run wait for the cutover window? | No. ELAS has no separate WhatsApp account. Run it locally behind the Cloudflare tunnel, like `ordelo_agg`, and point the callback URL at the local app | D17 and the ELAS run in §8.1 |
| Q4 | What happens to the universal rider codes 77 and 44? | Keep them | D18; OA-1 leaves the checks unchanged |

**Operational decisions.** Use the existing shared SFCS ingress sequentially and verify the app identity in both directions before and after switching. Confirm actual WABA membership and business numbers, active source/test DBs, legacy health path, CHKS menu and test destinations on the deployment machine. Check cron cadence against the installed job before changing documentation. The dry-run evidence belongs in the release record. Existing fixed availability and delivery-status notices outside the incident flows remain a separate follow-up (for example, `new_order_entry.send_new_order_closed_message` and the assigned/timeout branches in `agents/delivery.py`).

## 11. Relation to the OrdeloAgent incident plan

`OrdeloAgent/plans/2026-12-20-elas-bcfr-20-incident-fixes.md` items map as follows. A1 and A2 are OA-1, A3 is OA-2
with RA-3, and A5 is OA-3. A6 (refunds) is dropped: refunds stay manual (D3). B1–B6 are replaced by RA-1, RA-2, RA-5
and FE-1. Mark that plan superseded when this one starts.
