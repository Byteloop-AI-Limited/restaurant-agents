# ELAS move to restaurant-agents and delivery-support fixes (incident ELAS-BCFR-20)

Status: approved by the owner on 20 Dec 2026, except D11 (pending owner confirmation; it blocks RA-2). Supersedes the restaurant-side items (B1–B6) of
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

Two rules hold throughout:
- **The model and graph always run.** Code never writes a customer- or rider-facing reply and never matches intent with
  regexes. Tools guard state. Events (taps, hooks, timers) enter the graph as system cues, and the model writes the
  reply.
- **Refunds are manual.** No agent refunds, promises a refund or authorises one, and nothing does so automatically.

## 2. The incident in one table

| # | What happened (ELAS-BCFR-20, 20 Dec 2026) | Root cause | Fixed by |
|---|---|---|---|
| F1 | The rider sent the right restaurant code (60) five times; the agent never checked it | The rider model (`gpt-4.1-mini`) does not call `verify_restaurant_confirmation_code` for a bare number once notification turns are in the history (replay: 0/15) | OA-1 (A1) |
| F2 | The rider's typed "Yes" was treated as consent to cancel | The prompt lets a typed yes count as cancel consent | OA-1 (A2) |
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
| D11 | **Needs owner confirmation before RA-2 starts.** Replace the pre-model refund-timing reply (`refund_support.py`, ADR-0018 refund paragraph) with a model-owned reply: the model reads the same authoritative refund facts from a read-only tool or state projection and may confirm a refund only when `is_payment_cancelled` is literally true. Reason: the intercept answers any message containing "refund" without running the model, so it would stop F6's fix and breaks the no-scripted-replies rule | Found while writing this plan |
| D12 | Assembly kit: runtime prompt loader, runtime contract-test kit, one parameterised secrets script; `fly.toml` and `main.py` stay per app | Owner (Q10) |
| D13 | The owner chooses when to switch and does it manually, only after the testing gates pass; open ELAS threads are closed at the switch (ADR-0037) | Owner (Q11) |
| D14 | Idle suspend means no in-flight work (requests, jobs, agent runs) for the idle window, not "no open threads"; a hook wakes a suspended Machine | Owner (Q12) |
| D15 | Rider code (F1): `agent_node` emits the verify tool call itself for a bare 1–3 digit message on an unverified job; the model writes the reply from the tool result | Owner (Q13) |
| D16 | The support tools ship for SFCS, BNAT and ELAS in the same release | Owner (Q14) |
| D17 | Testing uses the local verification loop (`verify-test-order-local-setup`), driven by the implementing agent with the owner | Owner (Q15) |

Out of scope: the per-thread coordinator (architecture candidate 6); changes to how the card is charged; automatic
refunds; Restaurant Feedback changes; rider-location unification with the peer's ticketed pin.

## 4. Design

### 4.1 Delivery Address Confirmation module (candidates 1 and 5)

New runtime module `rest_agent/delivery_address.py`, the only writer of `is_delivery_address_confirmed`.

Interface (small, all pure over AgentState plus the customer projection):
- `record_card_sent(state, address) -> update`: called when a confirmation card is sent; stores the pending card's
  address version (a stable hash of the projected address) in state.
- `confirm(state, *, source: "tap" | "typed") -> Outcome`: succeeds only if a pending card exists and its address
  version equals the current address version; otherwise returns `no_pending_card` or `address_changed`.
- `address_changed(state, new_address) -> update`: resets to unconfirmed and clears the pending card.
- `require_confirmed(state) -> Refusal | None`: used by tools that must not run on an unconfirmed address.

Callers:
- `confirm_delivery_address` (tool) and the senders call `record_card_sent`.
- The callback `delivery_address_confirmation` (Yes tap) calls `confirm(source="tap")`, then runs the graph with a
  SystemMessage cue ("customer tapped Yes on the address card" or the refusal outcome). It sends nothing itself.
- New tool `confirm_delivery_address_reply` on the delivery agent: the model calls it when it judges that the customer
  typed a simple yes to the latest card. It calls `confirm(source="typed")` and returns a ToolMessage with the outcome.
  The prompt defines what counts and that "ok" and "I have updated the address" do not.
- `calculate_min_order_value` and `send_restaurant_menu_tool` call `require_confirmed` first and return a ToolMessage
  refusal (no database read, no state write) when unconfirmed.
- `capture_delivery_address`, `update_address_of_existing_user` and the address-update hook call `address_changed`.
- The address-update hook (`order_event_hooks.address_update`) stops sending "Address update received,
  processing..." and stops injecting `HumanMessage("Hi there, I have just updated my address.")`. It calls
  `address_changed` and runs the graph with a SystemMessage cue that the address was updated on the form; the model
  then sends a fresh card through `confirm_delivery_address`.

Tests cross the module interface (pending card present, absent, stale after a change, tap vs typed) plus one graph
test per caller showing the refusal ToolMessage and the system cue.

### 4.2 Customer address projection (candidate 2)

One function `delivery_address_from_customer(customer: CustomerMaster) -> DeliveryAddress` in the same module (or
`services/ordelo_service/datamodels/`), used by the card sender, `calculate_min_order_value` and the state update.
It carries `building_name` through to the card. `agent_wa_senders.confirm_delivery_address_wa` stops reading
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
  `update_delivery_instructions`. The tools read the order number and `rest_ref` from state and the sender from the
  inbound recipient. The model supplies only category, summary or note. `rest_ref` must belong to the app
  (identity, or a `RestaurantSelection` choice, as ELAS has ELAS and CHKS), else the tool returns `no_access`.
- The peer (`ordelo_agg`) imports `core` and `ChatSubscriptionAdapter` from the runtime; its graph keeps its own
  prompt rules and its rider-location tool.
- The delivery agent gets the tools through `delivery_tools` (one registration line; the conductor wires it at
  integration so RA-1 and RA-2 never edit the same file).

Pre-model refund reply (D11): `watomation/on_message_graph_handler.py:250-276` currently answers any refund-like
message with a fixed reply and never runs the model. With D11 confirmed, RA-2 deletes this branch and
`rest_agent/refund_support.py`. It adds a read-only tool `get_refund_status` that returns the authoritative facts
(`is_payment_cancelled`, `is_delivery_no_rider`, pickup and assignment flags). It also moves the "confirm a refund
only when the tool says `payment_cancelled` is true" rule into the delivery and triage prompts. That rule cannot be
proven against an LLM: it is covered by a tool-contract test (the tool returns exactly the authoritative facts and
fails closed when state is unreadable) and by live scenario S6b. This trades ADR-0018's hard guarantee (a fixed reply
that can only confirm a refund on a literal `True`) for a prompt rule plus a read-only tool; that is the trade-off the
owner is asked to confirm. ADR-0018 gets an "Amended by" note. If the owner rejects D11, the
intercept must at least run the graph (record the facts as a system cue) so Escalation stays reachable. RA-2 then
implements that variant.

### 4.4 Failed Delivery (ADR-0038)

- Contract (fixed now so both sides build in parallel):
  `POST {APP_URL}/rider-event-hooks/{rest_ref}/delivery-failed`. The body is the same delivery-summary dict that
  `post_delivery_timedout` publishes through `customer_notifier` today (OrdeloAgent `delivery_hooks.py:388`), plus
  `"reason": "refused_by_customer"`, published as a `delivery_failed` customer event. RA-3 reuses the recipient lookup
  and current-order check of `_release_timedout_delivery_if_current` (`rider_event_hooks.py:65`). It is idempotent per
  order and returns 200 at once, with the graph run as a background task (same pattern as `delivery-timedout`).
- Runtime (RA-3): new endpoint in `rider_event_hooks.py`; a `failed_delivery` terminal path in
  `specialist_lifecycle.py` (`released_specialist_state` plus a `delivery_outcome="failed"` fact); then
  `run_rest_graph_with_custom_msg` with a SystemMessage cue. The prompt rule: tell the customer the delivery was
  closed and support has their case, and never mention a refund outcome.
- OrdeloAgent (OA-2): operator SQL function records the Failed Delivery (dispatch and summary terminal state, in-flight
  row closed, reminders stopped). The rider thread is closed through the rider agent (system cue to the rider graph,
  no direct send). The restaurant hook above is posted. The first operator entry point is the database-operations
  skill; an Overwatch button can follow.

### 4.5 Assembly kit (candidate 4)

- `restaurant_agent_runtime.rest_agent.prompts.load_app_prompts(package: str) -> RestaurantPrompts` reads
  `rest_agent/prompts/*.md` from the app package (dine-in optional). Each app's `agent_recipe.py` shrinks to
  `PROMPTS = load_app_prompts(__package__)` and the existing `GRAPH_ADAPTER_FACTORY` line.
- `restaurant_agent_runtime.testing.app_contract`: a parametrised pytest kit (`assert_app_contract(app_module,
  identity, recipe)`) covering: prompts load, every tool named in the prompts exists in the graph, `/healthz` and
  `/internal/activity` respond, routers mounted, reservation router only where configured, identity and selection
  are consistent. Each app's tests call it once; the per-app recipe and identity tests keep only app-specific facts.
- `scripts/fly_deploy_env_secrets.sh --app {bnat|sfcs|elas|ordelo_agg}` replaces `apps/bnat/fly_deploy_env_secrets.sh`
  (moved, parameterised; it reads the same AWS secret names; never echoes values).
- `fly.toml` and `main.py` stay per app (they differ by name and by one flag).

### 4.6 Health and idle suspend (D14)

`apps/elas` already gets `/healthz` and `/internal/activity` from `create_restaurant_app`
(`web/app_factory.py:310,314`). RA-4's contract kit proves it for every app. Idle suspend needs no app code: after the
switch, the owner adds the `elas-agent` row to OrdeloAgent `fly_config` (`ordelo_datamodels/platform/fly_config.sql`).
`fly_idle_suspend()` then suspends the Machine after 3600 s with no in-flight requests, jobs or agent runs, and
`auto_start_machines=true` wakes it on the next webhook. OA-4 audits that every OrdeloAgent-to-restaurant hook either
tolerates a cold wake inside its 5 s `app_hook_post` timeout or retries. It also fixes the documented cron interval
mismatch (`fly_config.sql` says `*/15`, `docs/fly.io-deploy-guide.md:531` says `*/10`).

## 5. Code map

R = `packages/restaurant-agent-runtime/src/restaurant_agent_runtime`. Line numbers are from 20 Dec 2026 (`dev`).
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
| `R/rest_agent/agents/delivery.py:819-836` `delivery_tools` | Tool list | Adds `confirm_delivery_address_reply` (RA-1); conductor adds `order_support_tools(...)` and `get_refund_status` at integration | RA-1, C |
| `R/rest_agent/agents/delivery.py:742-753` | Sends `DELIVERY_TIMEOUT_PENDING_MESSAGE` directly | Not changed by this plan; recorded as a follow-up against the no-scripted-replies rule | — |
| `R/rest_agent/agents/agent_harness.py:84` `AgentState` (`customer_address` :119, `is_delivery_address_confirmed` :120, `retain_thread` :132) | State | Adds `pending_address_card` (address version) and `delivery_outcome` | C in wave 0, on the integration branch before worktrees are cut; RA-1 owns the rest of the file |
| `R/rest_agent/agents/agent_harness.py:312` `_last_turn_started_by_system_message`, :330 `update_customer`, :390 `_run_transfer_guards`, :415 `_transfer_check_retained_specialist_work`, :444 `transfer_to_triage` | Guards | Unchanged (D9 keeps the retained guard) | — |
| `R/rest_agent/agents/triage.py:416` `submit_restaurant_feedback`, :553 `triage_tools` | Triage only | Unchanged; triage gets `get_refund_status` if D11 is confirmed (conductor wiring) | C |
| new `R/rest_agent/delivery_address.py` | — | Module of 4.1 and projection of 4.2 | RA-1 |
| `R/services/ordelo_service/datamodels/customer_master_pymodel.py:20` `CustomerMaster` (`building_name` :25) | Model | Source for the projection; unchanged | — |

### 5.2 Runtime: senders, callbacks, hooks

| File:line | Today | Change | WP |
|---|---|---|---|
| `R/rest_agent/agent_wa_senders.py:206` `confirm_delivery_address_wa` (reads `building` ~211) | Card | Takes the projected address | RA-1 |
| `R/rest_agent/agent_wa_senders.py:328` `send_update_address_wa` (link ~341–342) | Form link | Unchanged | — |
| `R/watomation/on_callback_handler.py:83` `delivery_address_confirmation` | Sets the flag on tap | `confirm(source="tap")` then graph run with system cue | RA-1 |
| `R/watomation/routers/order_event_hooks.py:337/345` `address_update` (synthetic message ~363–376) | Direct send + synthetic HumanMessage | `address_changed` + system cue; no direct send | RA-1 |
| `R/watomation/routers/order_event_hooks.py:45,114` takeaway locks; :169/178 `payment_complete`; :393 `takeaway_ready` | — | Unchanged (`plans/serialize-takeaway-lifecycle-graph-executions.md:73`: no lock around delivery paths) | — |
| `R/watomation/routers/rider_event_hooks.py:133` `rider-inflight`, :180/:216 code hooks, :250/:282 enter hooks, :320 `delivery-timedout`, :346 `wa-location-response`; :65 `_release_timedout_delivery_if_current` | Rider events | Adds `/{rest_ref}/delivery-failed` modelled on `delivery-timedout` | RA-3 |
| `R/rest_agent/specialist_lifecycle.py:153` `retained_specialist_state`, :176 `released_specialist_state`, :215 `notify_release_and_optionally_terminate`; messages :33, :40 | Lifecycle | `failed_delivery` terminal path; no new fixed messages | RA-3 |
| `R/watomation/on_message_graph_handler.py:250-276` | Pre-model refund reply | Removed (D11) | RA-2 |
| `R/rest_agent/refund_support.py`; `tests/rest_agent/test_refund_support.py` | Regex + fixed replies | Deleted, replaced by `get_refund_status` (D11) | RA-2 |
| `R/rest_agent/rider_location_support.py` | Model-routed rider location | Unchanged (D9, ADR-0036) | — |

### 5.3 Runtime: assembly

| File:line | Today | Change | WP |
|---|---|---|---|
| `R/rest_agent/prompts.py:7` `RestaurantPrompts` (`dinein` optional :20) | Dataclass | Adds `load_app_prompts(package)` | RA-4 |
| `R/rest_agent/agent_runner.py:83` `_build_graph` (`extra_tools_by_agent`), :287 `run_rest_graph_with_custom_msg`, :545–580 adapter constructor | Graph assembly | Unchanged interface | — |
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
| `ordelo_datamodels/notifications/ordelo_wa_support_case.sql` (`_recipients` :101, `_raise` :141, subscription check ~162–172, `_claim` :257, `_record` :309, `_close` :337, `_purge` :367, grants :385–389) | ORDELO_WA support cases | Extract shared internals; add `restaurant_support_raise(p_rest_ref, p_recipient, p_order_number, p_category, p_summary)`; add `refused_delivery`; grants for service role only | C (OA-0) |
| `ordelo_datamodels/ordering/rider_instruction_update.sql` (`rider_instruction_save` :117, guard ~136–156, `_claim` :241, `_apply` :299, `_mark_notified` :390, `_acknowledge` :423, grants :479–481) | Instruction updates | Add `restaurant_rider_instruction_save(...)` sharing internals | C (OA-0) |
| `ordelo_datamodels/delivery/*`, `ordelo_datamodels/dispatch/*` (`dispatch_complete_func.sql`, `job_assign_dispatch.sql`), `job_rider_pickup_alerts.sql` | Delivery state, reminders | Failed Delivery operator function and terminal state; reminders skip failed jobs | C (OA-0) |
| `ordelo/job_exit.py` (`Verdict` :12, `decide` :19, `verdict_for` :44, `refuse_after_pickup` :58) | Exit verdicts | `refuse_after_pickup` leads to Failed Delivery recording, not just an alert | OA-2 |
| `watomation/routers/delivery_hooks.py` (`capture_delivery_payment` :217 scheduled :605; `cancel_payment` :261; `post_rider_event_inflight` :367 posting "rider-inflight" ~384; `post_delivery_timedout` :388; `/delivery-timedout` :813) | Delivery hooks | Add `post_delivery_failed` + `/delivery-failed` (OA-2); write back the capture result (OA-3) | OA-2, OA-3 |
| `ordelo/agents/rider_agent.py` (tools :1416–1441, `agent_node` :1453, `CANCEL_TAP_RE` :1482, `cancel_request` :1492, invoke :1506); `ordelo/agents/rider_agent_prompt.md:25` | Rider agent | A1: emit verify call for a bare 1–3 digit message on an unverified job (routing on `is_restaurant_confirmation_code_verified`, no DB call in `agent_node`); A2: a typed yes is not cancel consent | OA-1 |
| `utils_common/ordelo_wa/support.py`, `instructions.py`; `watomation/routers/customer_support_hooks.py` | Peer wrappers, alert tickets | Docstrings name the new RPCs' callers (runtime adapter); alert path unchanged | C |
| `config/environments.yaml` (`elas_agent` :19–23, `bnat_agent` :30–34, `ordelo_agg_waba` :49) | Routing | Add an `elas_waba` webhook row (ELAS number's Meta callback, test `https://elas-agg-test.ordelo.app/`); ELAS restaurant entry for mode switching; prod URL of `elas_agent` changed only at cutover | OA-4 |
| `ordelo_env/model.py:86` (`health_path` default `/healthz`) | — | Unchanged | — |
| `ordelo_datamodels/platform/fly_config.sql:270-271`; `docs/fly.io-deploy-guide.md:531` | Idle suspend | Fix the cron interval mismatch; document the `elas-agent` row | OA-4 |
| `.claude/skills/verify-test-order-local-setup/SKILL.md` + `scripts/` | STRK and ORDELO_WA only | New section "Restaurant WhatsApp agent (ELAS)" (section 8 of this plan) | OA-4 |
| `docs/to-do.md` | Incident item | Close the ELAS-BCFR-20 item when OA-1 ships | C |

### 5.6 restaurant-frontend (`/Users/basavaraj/bloop/restaurant-frontend`)

| File:line | Today | Change | WP |
|---|---|---|---|
| `config/whatsapp.ts:6` ELAS `ADDRESS_UPDATE_COMPLETE: 'https://wa.me/message/ZKY7RBA5RLWRO1'`; :11 SFCS; :16 BNAT | Short links with prefill set in Meta | `https://wa.me/<business number>` with no `text=` (numbers supplied by the owner) | FE-1 |
| `app/address-update/page.tsx` ~129–146 "Take Me To Whatsapp" | Success button | Unchanged apart from the link source; the payment link is unchanged | FE-1 |

### 5.7 Tests

New tests go into the default suite (`tests/rest_agent/...`, `apps/*/tests`). `tests/legacy_contract/` is excluded by
default (AGENTS.md) and is not the home for new tests, though RA-1 updates
`tests/legacy_contract/rest_agent/test_delivery_agent.py`, `test_agent_wa_senders.py`,
`tests/legacy_contract/watomation/test_on_callback_handler.py` and
`tests/legacy_contract/watomation/routers/test_order_event_hooks.py` where they assert the old behaviour.
`tests/rest_agent/test_graph_contract.py`, `tests/test_activity.py` and `tests/test_healthz.py` must stay green.

## 6. Cross-repo order

1. OA-0 SQL is applied to the test database before RA-2 or OA-2 code runs against it, then
   `python scripts/datamodels/drift_check.py` and `python scripts/datamodels/build_guide.py` (OrdeloAgent).
2. The Failed Delivery contract (4.4) ships on both sides in the same release window; the OrdeloAgent side tolerates
   404 from an app that has not deployed yet (log and continue).
3. Prod SQL is applied before the runtime release that calls it.
4. FE-1 can ship at any time; it only removes the prefill.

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
- Checkouts: an integration branch `feature/elas-move-delivery-support` in each repo. Each worker gets its own git
  worktree branched from it (`../restaurant-agents-wt/<task_id>`), so tests never collide. The conductor merges
  worktrees in wave order and resolves conflicts.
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

**Wave 0 (conductor, before any worker):** confirm D11 with the owner; add the two new `AgentState` fields
(`pending_address_card`, `delivery_outcome`) on the integration branch; then create branches and worktrees; write OA-0
SQL with `tests/sql` coverage and apply it to the test database (`ordelo-sql-test-db` skill locally, then the test
project); fix the Failed Delivery contract in the briefs.

**Wave 1 (parallel):**

| WP | Repo | Owns | Acceptance |
|---|---|---|---|
| RA-1 Address confirmation | restaurant-agents | `R/rest_agent/delivery_address.py` (new), `R/rest_agent/agents/delivery.py`, `R/rest_agent/agents/agent_harness.py`, `R/rest_agent/agent_wa_senders.py`, `R/watomation/on_callback_handler.py`, `R/watomation/routers/order_event_hooks.py` (address_update only), tests for these | Module tests for 4.1; `calculate_min_order_value` and menu refuse when unconfirmed (no DB call, asserted); tap and typed paths share `confirm`; address-update hook sends nothing directly and runs the graph with a SystemMessage; card shows `building_name`; also run explicitly (excluded from the default suite): `uv run pytest tests/legacy_contract/rest_agent/test_delivery_agent.py tests/legacy_contract/rest_agent/test_agent_wa_senders.py tests/legacy_contract/watomation/test_on_callback_handler.py tests/legacy_contract/watomation/routers/test_order_event_hooks.py` |
| RA-2 Order support | restaurant-agents | `R/rest_agent/order_support/` (new), `R/watomation/on_message_graph_handler.py` (refund branch), `R/rest_agent/refund_support.py` (delete), `apps/ordelo_agg/src/ordelo_wa_agent/{support_tools,graph}.py`, moved tests | Every outcome of both RPC families covered with fakes that mimic the RPC shapes; `rest_ref` outside the app is `no_access`; model-supplied order numbers are ignored; `ordelo_agg` tests unchanged in behaviour; no fixed refund reply remains (D11) |
| RA-3 Failed Delivery (runtime) | restaurant-agents | `R/watomation/routers/rider_event_hooks.py`, `R/rest_agent/specialist_lifecycle.py`, tests | Endpoint per contract; idempotent; releases the specialist; graph runs with a system cue; no direct send |
| RA-4 Assembly kit | restaurant-agents | `R/rest_agent/prompts.py`, `R/testing/` (new), `apps/*/src/*_agent/rest_agent/agent_recipe.py`, `apps/*/tests/test_*_{agent_recipe,identity}.py`, `scripts/fly_deploy_env_secrets.sh`, `apps/bnat/fly_deploy_env_secrets.sh` (remove), `apps/elas/DEPLOYMENT.md` | All four apps pass the contract kit, including `/healthz` and `/internal/activity`; app startup smoke (`uv run python -c "import elas_agent.main"` etc.) |
| OA-1 Rider code and cancel | OrdeloAgent | `ordelo/agents/rider_agent.py`, `ordelo/agents/rider_agent_prompt.md`, its tests | A bare 1–3 digit message on an unverified job always yields a verify tool call (including with notification turns in history); a typed "Yes" without a cancel tap never cancels; replay of `ORDELO-dispatch-1691` history verifies on the first code |
| FE-1 Address link | restaurant-frontend | `config/whatsapp.ts`, `app/address-update/page.tsx` if needed | Links open the right chat with no prefill; frontend vitest green (`NODE_OPTIONS=--no-experimental-webstorage`) |

**Wave 1 merge (conductor):** merge RA-1 to RA-4, OA-1 and FE-1; wire `order_support_tools(...)` and
`get_refund_status` into `delivery_tools` and `triage_tools`; run G0. RA-5's contract check depends on this wiring.

**Wave 2 (after the wave 1 merge):**

| WP | Repo | Owns | Acceptance |
|---|---|---|---|
| RA-5 Prompts | restaurant-agents | `apps/*/src/*_agent/rest_agent/prompts/{delivery_multiagent,triage_agent}_prompt.md` | Rules for D6, D9, D11 and Failed Delivery in all three apps; every tool named exists (contract kit); no fixed reply text in prompts beyond facts |
| OA-2 Failed Delivery (OrdeloAgent) | OrdeloAgent | `ordelo/job_exit.py`, `watomation/routers/delivery_hooks.py` (failed path), rider-agent cue handling, tests | Operator function leads to terminal state, rider graph cue, restaurant hook posted; reminders stop |
| OA-3 Capture record (A5) | OrdeloAgent | `watomation/routers/delivery_hooks.py` (capture path), readers of `requires_capture`, tests | Capture result recorded for WhatsApp orders; no change to when the card is charged (D2) |

OA-2 and OA-3 both touch `delivery_hooks.py`: run them in sequence, or give OA-3 only the capture function and merge
carefully. The conductor decides at launch.

**Wave 3:**

| WP | Repo | Owns | Acceptance |
|---|---|---|---|
| OA-4 Ops and verification kit | OrdeloAgent | `config/environments.yaml` (new rows only), `.claude/skills/verify-test-order-local-setup/` (new section and helpers), `docs/fly.io-deploy-guide.md`, `ordelo_datamodels/platform/fly_config.sql` (comment or cron fix, SQL applied by C) | `python -m ordelo_env status` lists the ELAS rows; the skill section runs end to end in a dry run |
| DOC-1 Docs | restaurant-agents | `docs/multi_agent_system.md`, `docs/delivery_whatsapp_agent.md`, `docs/webhook_endpoints.md`, `docs/ordelo_whatsapp_support.md`, `docs/onboarding-new-fly-app.md` | Docs describe the shipped behaviour; ADR-0018 gets the D11 "Amended by" note (conductor) |

**Integration (conductor):** merge waves 2 and 3; run G0–G1 again; then G2 with the owner.

## 8. Testing gates

| Gate | What | Pass |
|---|---|---|
| G0 Offline | restaurant-agents: `uv sync --all-packages`, `uv run ruff check .`, `uv run pytest`, `git diff --check`, startup import of all four apps. OrdeloAgent: `ruff check .`, `pytest`. Frontend: vitest | All green |
| G1 SQL | OrdeloAgent `tests/sql` for OA-0 on the throwaway database; applied to the test project; `drift_check.py` clean apart from known local limits | Green |
| G2 Local live | The verification loop below, ELAS on the test host | Every scenario passes with evidence |
| G3 Fly | Deploy `elas-agent` (no traffic): `/healthz` 200, `/internal/activity` shows idle; suspend and wake by a hook within the 5 s timeout or a retry | Pass |
| G4 Switch | Owner switch (section 9), then one canary order | Pass, rollback ready |

### 8.1 New section for `verify-test-order-local-setup` (OA-4 writes it)

"Restaurant WhatsApp agent (ELAS)". Facts the section must state:
- Local port: `scripts/run-agent.sh --app <app>` always binds 3101. ELAS, BNAT and the ORDELO_WA peer all share it.
  The Cloudflare tunnel maps both `elas-agg-test.ordelo.app` and `rest-agent-test.ordelo.app` (the BNAT and peer test
  URL) to `localhost:3101`. One app runs at a time and is restarted per app; the section says how to switch.
- SFCS: `sfcs-agg-test.ordelo.app` has no ingress in `~/.cloudflared/config.yml`, so S11's SFCS leg cannot reach the
  laptop. The owner adds the ingress, or S11 tests SFCS by running it on 3101 behind `rest-agent-test.ordelo.app` with
  `SFCS_APP_URL` pointed there.
- Owner-run step: pointing the ELAS number's Meta callback at the test host sends every real ELAS customer to the laptop
  for the whole run. The owner does it in a quiet window (as in the cutover), and switches it back straight after.
- Routing with `python -m ordelo_env`: plan, then apply, `elas_agent` to test (sets `ELAS_APP_URL` to
  `https://elas-agg-test.ordelo.app`), and the new `elas_waba` webhook row to test (the ELAS number's Meta callback).
  Before cutover, "prod" for ELAS is still legacy `elai`. Switch back to prod after the run. Use the deployed-code gate
  (`deploy_probe.py`) only after cutover.
- Restaurant mode: ELAS (and CHKS if tested) in `test` mode via `ordelo_env`, so orders go to test admins and test
  riders.
- Payment: `/paid3100` simulated payment. The shared factory registers it for every app (`web/app_factory.py:120`,
  `on_message_graph_handler.py:172-175`); confirm it works for ELAS in test mode as the first G2 step.
- The chat: WhatsApp Web tab in the `10hith` Chrome profile (`wa_chat.py`), the kitchen and rider in Telegram Web
  (existing sections 4–5), evidence via `db_evidence.py` and `scripts/thread_messages.py` (database-operations skill).
  Keep phone numbers and codes out of reports.

Scenarios (each with chat, thread and database evidence):

| # | Scenario | Expected |
|---|---|---|
| S1 | New customer: delivery, address form, back to WhatsApp via the link | Chat opens with no prefill; the model sends a fresh card with `building_name` |
| S2 | Type "ok" to the card | Not a confirmation; the model asks again in its own words |
| S3 | Type "yes" to the card | Model calls `confirm_delivery_address_reply`; outcome confirmed; menu offered |
| S4 | Tap Yes, then change the address | Confirmation reset; minimum-order and menu refuse until a new card is confirmed |
| S5 | Pay, rider accepts, customer sends floor and entry notes | `update_delivery_instructions` succeeds; the rider sees the note in Telegram |
| S6 | Mid-delivery "I want a refund" | Model runs (no fixed reply), calls `escalate_to_overwatch` with `refund_request`; Overwatch alert; no refund promised |
| S6b | "Has my refund been issued?" with and without `is_payment_cancelled` true | The model calls `get_refund_status` and confirms issuance only when it is true (D11) |
| S7 | Rider sends the bare restaurant code | Verify tool called at once; code accepted |
| S8 | Rider types "Yes" to a non-cancel question | Not cancelled |
| S9 | Operator records a Failed Delivery | Dispatch terminal, rider reminders stop, the customer gets a model-written message without a refund promise, and the thread is released |
| S10 | Wings and Things (CHKS) selection; Elai dine-in reservation | Unchanged behaviour; support tools accept the CHKS order |
| S11 | SFCS and BNAT smoke (one order each, S3 + S6) | Same behaviour in both apps |

## 9. Cutover runbook (owner-run, after G3)

1. Quiet window: no ELAS or CHKS order short of completed or failed, no uncollected takeaway, no paid order awaiting the
   restaurant (query via the database-operations skill).
2. Set the `elas-agent` Fly secrets with `scripts/fly_deploy_env_secrets.sh --app elas`; deploy with
   `scripts/deploy-agent.sh --app elas`; check `/healthz` and `/internal/activity`.
3. Close open `ELAS` threads (`is_active = false`) in the `thread` table (ADR-0037). This is a bulk update; the owner
   approves the exact statement and its row count first.
4. Flip `ELAS_APP_URL` (`ordelo_env` prod value becomes `https://elas-agent.fly.dev`), the AWS callback setting and the
   ELAS number's Meta callback to the new app.
5. Canary: one real ELAS order end to end (S1, S3, S5).
6. Add the `elas-agent` row to `fly_config` for idle suspend.
7. Keep legacy `elai` deployed without traffic for 48 hours, then retire it (App Runner service, its URL in
   `environments.yaml`).

Rollback: flip `ELAS_APP_URL`, the AWS callback and the Meta callback back to `elai`; threads created by the new app
are not reopened there.

## 10. Risks and open items

- D11 needs the owner's confirmation (it amends ADR-0018) and blocks RA-2.
- G2 needs the ELAS Meta callback on the test host (owner-run, quiet window) and an SFCS tunnel decision.
- The ELAS WABA number, AWS `elas_waa_*` secret, `ELAS_APP_URL` handling, `restaurant_master` rows and the CHKS menu
  route are cutover prerequisites, found open by the parity review; check each in wave 0.
- The restaurant-order RPCs give the runtime a direct database dependency on OrdeloAgent RPCs (ADR-0036); the grants
  must stay service-role only.
- Cold wake versus the 5 s hook timeout (OA-4 audit).
- `delivery.py:742-753` still sends a fixed timeout message directly; it is recorded as a follow-up.

## 11. Relation to the OrdeloAgent incident plan

`OrdeloAgent/plans/2026-12-20-elas-bcfr-20-incident-fixes.md` items map as follows. A1 and A2 are OA-1, A3 is OA-2
with RA-3, and A5 is OA-3. A6 (refunds) is dropped: refunds stay manual (D3). B1–B6 are replaced by RA-1, RA-2, RA-5
and FE-1. Mark that plan superseded when this one starts.
