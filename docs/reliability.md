# Reliability notes (RR-9)

This is a plain accounting of what RingRoute's webhook/background-task
pipeline actually guarantees today, and what it doesn't — written after an
explicit audit of every `/webhook/*` and `/tools/*` endpoint plus the
`run_call_analysis` → HubSpot sync → SMS chain, not assumed from each
module's own (already-passing) unit tests in isolation.

## What's covered

### Idempotency keys, end to end

| Event / action | Dedupe key | Table |
|---|---|---|
| Retell `call_started`/`call_ended`/`call_analyzed` | `f"{retell_call_id}:{event}"` | `action_log` |
| Post-call HubSpot sync | `f"hubspot_sync:{call_id}"` | `action_log` |
| Post-call SMS follow-up | `f"sms_outbound:{call_id}"` | `action_log` |
| Escalation owner alert (RR-9) | `f"escalation_sms:{call_id}"` | `action_log` |
| Inbound SMS reply | `f"sms_inbound:{message_sid}"` | `action_log` |
| A booked appointment slot | the slot's own `start_time` | unique constraint on `appointments` |
| A returning lead's HubSpot contact | email, falling back to phone | HubSpot's own upsert-by-identifier |

Every one of these is a real, enforced uniqueness guarantee (a DB unique
constraint, not just "don't call it twice in application code"), and the
RR-9 end-to-end replay test (`tests/test_pipeline_reliability.py::
test_end_to_end_replay_full_pipeline_is_idempotent`) exercises them
together, in the real call order (`call_started` → mid-call `upsert_lead` →
mid-call `book_slot` → `call_ended` → analysis → HubSpot sync → SMS),
posted twice in full — not each module's dedupe tested in isolation, which
RR-6/7/8 already covered on their own.

### Fail-closed, and what's left partially applied

Every external integration (Claude analysis, HubSpot, Twilio) fails
closed: a missing credential or a non-2xx response is logged and the
specific side effect (the LLM-generated summary, the HubSpot contact, the
SMS) simply doesn't happen, leaving the pre-existing state (the bare `Call`/
`Lead` rows) exactly as it was — never a half-written row, and never one
integration's failure corrupting another's data.

### Retried automatically (webhook/tool-call level, by the sender) vs. not (background tasks)

- **Automatic, sender-driven retries**: every `/webhook/*` and `/tools/*`
  endpoint's job is to either (a) do the synchronous part of its work and
  return a 2xx, or (b) let an unhandled exception propagate into FastAPI's
  default 5xx, which Retell/Twilio treat as "redeliver this." Confirmed for
  each endpoint in this repo as part of this audit:
  - `/webhook/retell`: only `IntegrityError` (the dedupe conflict) is
    caught; anything else raises -> 500.
  - `/webhook/twilio-sms`: same — and this is the one place the audit found
    an actual bug (see "Findings" below).
  - `/tools/check-availability`, `/tools/upsert-lead`: no broad catches at
    all.
  - `/tools/book-slot`: only the specific `IntegrityError` from the
    double-booking race is caught (and turned into a clean "slot taken"
    response, which is correct — that's an expected outcome, not a bug).
  - `/tools/escalate` (RR-9): the DB write (the actually-important part) is
    unguarded and raises normally on an unexpected error; only the Twilio
    send itself is caught (a broken/misconfigured owner-alert SMS
    shouldn't make the *tool call* look like it failed to the agent, since
    the escalation was already correctly recorded).
- **Not automatically retried, by documented design**: once a webhook
  response has been sent, `run_call_analysis` (the LLM analysis → HubSpot
  sync → SMS chain) runs as a `BackgroundTasks` job with no queue behind
  it. A failure there is logged and swallowed — intentionally, so it can't
  crash the task runner — but nothing re-attempts it. This was true before
  RR-9 and remains true after; RR-9 didn't add a queue (explicitly out of
  scope) and didn't change this tradeoff, only fixed two ways it was being
  violated in practice (see "Findings").

## What's not covered (be honest about the gaps)

- **No dead-letter queue.** A background-task failure (LLM error, HubSpot/
  Twilio down, a DB error) is a log line, nothing else. There's no record
  of "this call's analysis never ran" to come back to later beyond
  `calls.summary`/`qualification_score`/`is_qualified_lead` simply being
  `NULL` and `Lead.crm_synced` staying `False` — which is queryable, but
  nothing surfaces it proactively.
- **No manual reprocessing tool.** If a background task does fail, the only
  way to retry it today is to call `run_call_analysis`/`sync_lead_to_
  hubspot`/`send_sms_for_call` by hand (e.g. from a Python shell against
  the real DB) — there's no endpoint or CLI command for "redo this call's
  pipeline."
- **No alerting on a failed background task beyond logs.** A HubSpot sync
  or SMS send failing is `logger.exception(...)` and nothing more — no
  owner notification, no metric, no retry queue depth to watch. (The RR-9
  escalation SMS is a live, synchronous, in-call alert for a *different*
  thing — the agent recognizing it needs a human — not a meta-alert about
  the pipeline's own health.)
- **The action-log-before-work ordering.** Every dedupe row (`action_log`)
  is inserted and committed *before* the work it guards runs. This is
  deliberate and documented at each call site (see `app/post_call_
  analysis.py`'s "Sync vs. background" section) — it's what makes a
  *replayed* delivery cheap to detect — but it also means a crash between
  that commit and the work actually finishing leaves the event marked
  "handled" even though it wasn't. This is an accepted tradeoff already
  called out in the code before RR-9, not something this task's audit
  found newly broken, and it wasn't in scope to redesign (that would mean
  either two-phase commit semantics or a real queue — the kind of
  durability this demo explicitly trades away, see `app/post_call_
  analysis.py`'s module docstring).

## Findings from this audit (RR-9 part 2)

Two real bugs were found and fixed; everything else checked out as already
correct.

1. **`/webhook/twilio-sms` swallowed every unexpected error into a 200.**
   `app/sms_inbound.py`'s `handle_inbound_sms` wrapped its entire body in a
   blanket `except Exception: logger.exception(...); db.rollback()` and
   never re-raised. The webhook route always returned the empty-TwiML 200
   regardless, so a genuine, transient failure (a dropped DB connection, a
   momentary deadlock) looked identical to Twilio as a fully successful
   delivery — no retry would ever happen, and the message was silently
   dropped. Fixed by letting an unexpected error propagate normally (the
   two genuinely-expected "nothing to do" outcomes are still plain early
   returns, not exceptions), so FastAPI's default 500 reaches Twilio and it
   can redeliver. Regression tests:
   `tests/test_pipeline_reliability.py::
   test_handle_inbound_sms_propagates_unexpected_error` and
   `::test_webhook_twilio_sms_returns_500_not_200_on_unexpected_error`.

2. **An unexpected HubSpot-sync failure could silently take the independent
   SMS send down with it, on the shared DB session.** `run_call_analysis`
   runs `sync_lead_to_hubspot` and `send_sms_for_call` against the *same*
   `db` session, each in its own `try/except Exception` so one integration
   failing can't block the other — that part was already correct and
   already tested (RR-8's `test_run_call_analysis_sends_sms_even_when_
   hubspot_sync_fails`). But those `except` blocks didn't call
   `db.rollback()`. If HubSpot sync failed with something neither its own
   `IntegrityError` (dedupe) nor `HubSpotError` (API-level) handling
   caught — a genuinely unexpected DB error — SQLAlchemy leaves that
   session's transaction in a state where every later use raises
   `PendingRollbackError`, regardless of what caused the original failure.
   The very next thing that runs on that same session is `send_sms_for_
   call`'s first query — so an unrelated HubSpot failure mode (one neither
   existing test exercised, since both existing tests only cover the
   "cleanly fails closed" case: missing credentials) would have silently
   blocked the SMS too. Fixed by adding `db.rollback()` to both chained
   integrations' `except` blocks. Regression test:
   `tests/test_pipeline_reliability.py::
   test_unexpected_hubspot_failure_does_not_block_sms_on_shared_session`
   (confirmed to actually fail with `PendingRollbackError` when the fix is
   reverted).

One secondary, smaller issue was also fixed along the way: `run_call_
analysis`'s own docstring already claimed "never raises... a DB error...
is logged and swallowed," but the one commit persisting `calls.summary`/
`qualification_score`/`is_qualified_lead` had no `try/except` around it at
all, so a failure there would have propagated out of the whole function
uncaught — skipping the HubSpot/SMS chain entirely, not just "not updating
those three columns." Wrapped in the same log-and-continue pattern as every
other step in that function (both downstream integrations gate on the
in-memory `analysis` object, not a re-read of those columns, so they're
unaffected by this commit having failed). Regression test:
`tests/test_pipeline_reliability.py::
test_failure_persisting_analysis_result_does_not_abort_hubspot_and_sms_chain`.

Everything else audited came back clean: `/tools/check-availability`,
`/tools/upsert-lead`, and `/tools/book-slot` were already correct (no
broad exception swallowing; `book_slot`'s one caught exception is the
specific, expected double-booking race, not a bug); the `action_log`
unique-constraint dedupe pattern holds correctly across every endpoint
when the full, real delivery sequence for one call is replayed twice (not
just one event in isolation) — see the end-to-end replay test above.
