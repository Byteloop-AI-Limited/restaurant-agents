# Ordelo WhatsApp pre-launch interactions

Status: implemented in the working tree. This plan covers the number of distinct WhatsApp senders who message the public Ordelo number during the launch hold.

## Survey table assessment

The referenced [Telegram Rider Readiness Surveys](t3-thread://v2/65fd462a-baa4-46f9-bb9d-20b64a80fd7d/2ec97b73-7d8d-4f53-9c63-3c4204661c83) started with an outbound message to known riders. Its report answers who was sent the survey and who tapped an answer. The WhatsApp hold starts with a message from a sender who may be new to Ordelo.

| Existing table | Why it does not fit this count |
| --- | --- |
| `t_survey` | Stores a Telegram bot, audience and question definition. Its SQL checks do not allow a public WhatsApp audience. |
| `t_survey_recipient` | Mandatory Telegram user and chat IDs; registration looks up linked riders in `rider_master`. Send state and answers feed the existing report. |
| `t_survey_run` | Mandatory Telegram IDs and guided-demo step, state and expiry. Repeated attempts are intentional. |

Use **Pre-launch interactions** as the report label and `pre-launch-interactions` as its key. Reuse the survey's service-only RPC and database-enforced uniqueness patterns. A single WhatsApp table covers this capture without expanding the Telegram schema or reporting contract. [Survey schema](../../OrdeloAgent/ordelo_datamodels/telegram/t_surveys.sql#L141) · [Survey report contract](../../OrdeloAgent/docs/telegram-surveys.md#3-data-model) · [Survey RPC wrapper](../../OrdeloAgent/ordelo_surveys/storage.py)

## Capture and reporting

1. Count distinct public **WhatsApp sender numbers**. Capture the first eligible inbound `MessageHandler` update from each number, whether it is text or another supported message type. Button and list callbacks still receive the existing hold response. They contribute zero to this measure, as do delivery statuses, menu visits, Overwatch test messages and messages routed with the hold off. A person using two numbers contributes two.
2. Add `ordelo_wa_hold_interaction` with `campaign_key text`, `sender_phone text` in the same international digits-only format as the inbound handler, `wa_name text` nullable, and `first_seen_at timestamptz default now()`. Use `(campaign_key, sender_phone)` as the primary key. Store the WhatsApp profile name from `from_user.name`, using the same `display_name` sanitizer as the greeting. Save `NULL` if the name is missing or unusable, and allow a later message to fill that blank. Keep the first usable name and first-seen time. The captured number conveys no consent for follow-up messaging. [Display name handling](../apps/ordelo_agg/src/ordelo_wa_agent/messages.py)
3. Add `ordelo_wa_hold_interaction_record(p_campaign_key, p_sender_phone, p_wa_name)`. Validate the campaign and phone, enforce the display-name length limit in SQL, exclude the current Overwatch list using the same normalization as the hold filter, and skip capture if that list cannot be read. Use `ON CONFLICT` to fill a missing name only when the new value is usable. Return a small JSON result such as `recorded`, `name_filled`, `already_recorded`, `overwatch`, `allowlist_unavailable` or `invalid_input`. This handles concurrent arrivals and provider replays after a process restart without increasing the count. Enable RLS, restrict table access and grant RPC execution to the service role. Use the peer's existing database client.
4. Record through the guarded plain-message handler after recipient, sender and update validation and independently of the ten-minute reply cooldown and the outcome of sending the card. Bound the database call. On timeout or error, log a counter or structured outcome without the phone, profile name or raw message ID, and still send the normal hold response. An unsuccessful write can be recovered by a later eligible message from that number. A sustained outage can undercount the audience.
5. Start with a read-only operator query. Retain the campaign count after opening public conversations. If an operational need for the numbers and display names remains, agree a retention period before rollout and give operators a documented way to keep the aggregate before removing those fields. Provide the count in routine reporting, with access to individual numbers and display names restricted to authorized operators.

```sql
select 'Pre-launch interactions' as report, count(*) as unique_whatsapp_numbers
from public.ordelo_wa_hold_interaction
where campaign_key = 'pre-launch-interactions';
```

## Release and reuse

- Capture starts when the recorder is deployed with `ORDELO_WA_HOLD=on`. The proposed table starts empty. The current hold does not save historical senders, so the report cannot recover earlier messages from the hold data.
- Keep the capture key alongside the event-specific hold copy, with no new environment variable. On launch day, `ORDELO_WA_HOLD=off` removes the hold handlers and stops capture. For later maintenance, update the card and set the capture key to `None`. For another measured event, set a fresh campaign key before enabling hold mode again.
- Require a valid Meta signature for the recording side effect using the Ordelo peer's existing app secret. Verify both valid and invalid signatures using local webhook fixtures. The existing webhook dispatch and welcome remain available under the platform-wide PyWA decision. [Webhook decision](../docs/adr/0022-disable-webhook-signature-validation.md) · [Public hold decision](../docs/adr/0032-ordelo-wa-prelaunch-guard.md)
- Apply and verify the SQL before deploying the peer. The database change is additive. Roll back the peer if needed and preserve the rows for reporting. [Peer deployment and hold switch](../apps/ordelo_agg/DEPLOYMENT.md#whatsapp-public-hold)

## Codemap

| Location | Planned work |
| --- | --- |
| `OrdeloAgent/ordelo_datamodels/ordering/ordelo_wa_hold_interaction.sql` (new) | Own the table, atomic recorder, access grants, verification SQL and count query. Follow the capability SQL header and update the database index and generated guide. [Capability index](../../OrdeloAgent/ordelo_datamodels/README.md) · [Existing peer RPC pattern](../../OrdeloAgent/ordelo_datamodels/ordering/ordelo_wa_entry.sql) |
| `OrdeloAgent/tests/sql/test_ordelo_wa_hold_interaction_sql.py` (new) | Exercise duplicate and concurrent insert, filling a missing name without changing the count or first-seen time, preserving an existing name, a second sender, campaign separation, invalid input, Overwatch and missing allowlist, and role grants. Register the SQL in the scratch database fixtures and run the drift check. [SQL fixtures](../../OrdeloAgent/tests/sql/conftest.py) · [Drift checker](../../OrdeloAgent/scripts/datamodels/drift_check.py) |
| `restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/app.py` and `inbound.py` | Keep the priority-10 PyWA filter. Route `MessageHandler` to the recording path after validation. Leave button and list selections on the reply-only path. Wire the recorder into the peer with `settings.database_client`. [PyWA registration](../apps/ordelo_agg/src/ordelo_wa_agent/app.py#L83) · [Inbound handler](../apps/ordelo_agg/src/ordelo_wa_agent/inbound.py#L16) |
| `restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/hold.py` and a peer-local `hold_interactions.py` | Hold owns the event's optional campaign key and the greeting cooldown. The small recorder owns the asynchronous RPC call, timeout and outcomes. [Hold](../apps/ordelo_agg/src/ordelo_wa_agent/hold.py#L17) · [Existing peer RPC call](../apps/ordelo_agg/src/ordelo_wa_agent/progress.py#L193) |
| `restaurant-agents/apps/ordelo_agg/tests/test_hold.py` and `test_menu_navigation.py` | Assert a valid held message is recorded before cooldown can suppress the reply, and exercise Overwatch, callbacks, wrong inbox, replay, disabled capture, hold off and write failure. Verify the personalized card and Open menu link through the offline Meta webhook fixture. [Hold tests](../apps/ordelo_agg/tests/test_hold.py) · [Webhook tests](../apps/ordelo_agg/tests/test_menu_navigation.py) |
| `restaurant-agents/apps/ordelo_agg/DEPLOYMENT.md` | Add the report query and operator steps for launch, later reuse, and retention. [Runbook](../apps/ordelo_agg/DEPLOYMENT.md#whatsapp-public-hold) |

## Acceptance check

In the offline verification, a public sender messages twice and the report shows one. A second public sender brings it to two. Replaying an update, tapping a button, or messaging from Overwatch leaves it at two. With the recorder down, the public sender still sees the personalized card and can open the Orpington menu. With hold off, the sender reaches the assistant and the count stays at two. After SQL and peer release, use an authorized WhatsApp canary to confirm the customer experience and compare the count before and after, allowing for concurrent public traffic.
