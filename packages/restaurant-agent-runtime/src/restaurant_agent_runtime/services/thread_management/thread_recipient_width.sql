-- =============================================================================================
-- thread_recipient_width.sql (restaurant-agents thread capability; owner of public.thread)
-- Forward migration: widen public.thread.recipient from varchar(12) to varchar(15).
-- =============================================================================================
-- WHY       The Ordelo WhatsApp peer (ORDELO_WA) gives every sender accepted by its PHONE pattern
--           ([1-9][0-9]{6,14}) a durable conversation thread, stored as the exact 7-15 digit string
--           (plans/ordelo-wa-conversation/agent-and-threads.md, "Recipient width and migration ownership").
-- SAFETY    Widening a varchar is a catalogue-only change in PostgreSQL (no table rewrite, no index rebuild), but it
--           takes a brief ACCESS EXCLUSIVE lock: run with a short lock_timeout and retry if it times out.
--           Verified before the live apply (7 Dec 2026): no view, rule, index or trigger depends on the column; the
--           legacy thread functions take and return unconstrained varchar, so their signatures are unchanged.
-- ROLLBACK  Keep the wider column on any peer rollback: narrowing would reject existing 13-15 digit recipients.
-- RUN       Idempotent: does nothing once the column is 15 or wider.
-- =============================================================================================
SET LOCAL lock_timeout = '3s';

DO $$
BEGIN
    IF (SELECT character_maximum_length FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'thread' AND column_name = 'recipient') < 15 THEN
        ALTER TABLE public.thread ALTER COLUMN recipient TYPE varchar(15);
    END IF;
END;
$$;
