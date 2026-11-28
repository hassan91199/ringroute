# RingRoute

RingRoute is an AI voice-agent portfolio demo: an AI receptionist / lead-qualification
agent for a service business (e.g. a contractor, clinic, or salon) that handles inbound
calls, qualifies the caller, books them, and follows up automatically.

Full product brief: ClickUp task
[z8tj1hb41t](https://app.clickup.com/t/z8tj1hb41t) — "Portfolio demo: AI voice agent
for inbound/outbound calls".

## Architecture diagram

```mermaid
sequenceDiagram
    participant Caller
    participant Retell as Retell AI (voice agent)
    participant API as FastAPI backend
    participant DB as Postgres
    participant LLM as OpenAI (post-call analysis)
    participant HubSpot
    participant Twilio
    participant Dashboard as Next.js dashboard

    Caller->>Retell: Inbound call
    Retell->>API: POST /webhook/retell (call_started)
    Retell->>API: POST /tools/check-availability (mid-call)
    API->>DB: read business-hours + appointments
    Retell->>API: POST /tools/upsert-lead (mid-call)
    API->>DB: write Lead
    Retell->>API: POST /tools/book-slot (mid-call)
    API->>DB: write Appointment
    Note over Retell,API: POST /tools/escalate instead,<br/>any time the agent can't help
    Retell->>API: POST /webhook/retell (call_ended, transcript)
    API->>DB: write Call.transcript, status
    API-->>LLM: analyze transcript (background task)
    LLM-->>API: structured summary + qualification score
    API->>DB: write summary/score/is_qualified_lead
    API->>HubSpot: upsert contact + note (if qualified)
    API->>Twilio: send follow-up SMS (if qualified)
    Twilio-->>Caller: SMS (booking link or confirmation)
    Caller-->>Twilio: SMS reply (e.g. "YES")
    Twilio->>API: POST /webhook/twilio-sms
    API->>DB: log message, confirm appointment
    Dashboard->>API: GET /api/calls, GET /api/calls/{id}
    API-->>Dashboard: call list + detail (read-only)
```

## Architecture

The system works in five steps:

1. **Inbound call handling** — Retell AI
   answers the call and runs a scripted qualification flow with the caller.
2. **Mid-call tool use** — the voice agent calls out to a FastAPI backend over
   webhooks to check availability, create or update a lead record, and book a slot.
3. **Post-call processing** — the call transcript and a structured summary are saved
   to PostgreSQL, the lead is pushed to HubSpot, and a 2-way SMS
   follow-up with a booking link goes out via Twilio.
4. **Human handoff** — the agent escalates to a human whenever it's unsure, and an
   action log ensures the same lead is never processed twice.
5. **Dashboard** — a small Next.js app lists calls, and shows each call's transcript,
   qualification score, and status.

Stack: Python/FastAPI, PostgreSQL, Redis, Next.js, Retell AI, Twilio (SMS),
OpenAI for post-call summary/scoring, HubSpot, Docker.

## Out of scope

This project does not include, now or later:

- Building a telephony provider (it uses one, it isn't one).
- Multi-tenant billing.
- Real customer data.
- Industry-specific compliance work (HIPAA, etc.).

## Deployment policy

This demo is not kept live or publicly reachable. It's shown through a recorded
60-90 second walkthrough and screenshots instead. When infrastructure is needed —
for an actual client call, for example — it's brought up on demand via Terraform and
torn down again afterward. Nothing in this repo deploys or keeps anything running on
its own.

## Status

Voice platform and CRM are decided: **Retell AI** for the voice agent, **HubSpot** for
the CRM. The `calls`, `leads`, and `action_log` tables (with Alembic migrations) are in
place, and `leads.hubspot_contact_id` already reflects the CRM choice.

Done so far:

- Postgres schema + migrations for `calls`, `leads`, `appointments`, `action_log`.
- Retell agent config: a versioned inbound qualification + booking flow
  (`retell/agent_config.md`, `retell/agent_config.json`,
  `retell/conversation_flow.json`) that greets the caller, qualifies them,
  collects name/callback number/service/urgency for a human follow-up, and —
  via three mid-call tool calls — can save the lead, check a fixed
  business-hours schedule, and book a specific slot on the call itself.
- A real inbound webhook receiver (`/webhook/retell`) that verifies Retell's
  signature, records `call_started`/`call_ended`/`call_analyzed` events into `calls`,
  and uses `action_log` to make replayed deliveries a no-op.
- Mid-call tool-calling endpoints (`app/retell_tools.py`:
  `/tools/check-availability`, `/tools/upsert-lead`, `/tools/book-slot`)
  behind the same `X-Retell-Signature` verification as the webhook, backed
  by a hardcoded Mon-Fri/9-5/1-hour-slot policy (`app/scheduling.py`) with no
  external calendar integration.
- Real post-call analysis (`app/post_call_analysis.py`): once `call_ended`
  lands with a transcript, an OpenAI Structured Outputs call generates a structured
  summary and qualification score tailored to this business's qualification
  flow (lead quality, service requested, urgency, booking outcome), stored
  in `calls.summary`/`calls.qualification_score`. Runs as a background task
  off the webhook request, gated by the same `action_log` idempotency check
  so a replayed webhook never re-runs (and re-bills) the LLM call. Replaces
  the earlier placeholder that just mirrored Retell's own generic
  `call_analysis.call_successful` boolean.
- CRM sync to HubSpot (`app/hubspot_sync.py`, `app/hubspot_client.py`):
  chained directly onto the end of the RR-6 analysis run, so it fires as
  soon as both the `Lead` row and the analysis result exist together. Gated
  on a new, queryable `calls.is_qualified_lead` column (persisted straight
  from the model's own structured judgment, not re-derived from
  `qualification_score` or parsed back out of `calls.summary`) — only
  qualified leads get pushed. Upserts a HubSpot contact by email (falling
  back to phone) via HubSpot's own `batch/upsert` endpoint, then attaches
  the call summary/service/urgency as a Note engagement. Idempotent two
  ways: an `action_log` row keyed by call id stops the same call's sync
  from running twice, and HubSpot's upsert-by-email-or-phone stops a
  returning lead's *different* call from creating a duplicate contact. On
  success, sets `Lead.hubspot_contact_id`/`crm_synced`/`crm_synced_at`.
- Two-way Twilio SMS follow-up (`app/twilio_client.py`, `app/sms_outbound.py`,
  `app/sms_inbound.py`, `app/twilio_signature.py`): chained onto the end of
  the same RR-6 analysis run as the HubSpot sync, but independently of it —
  a HubSpot failure/misconfiguration never blocks the SMS send and vice
  versa. Sends to `Lead.phone` only for a qualified call with a phone on
  file: a confirmation naming the actual booked time (looked up from the
  `Appointment` row by `call_id`) if one was booked on the call, otherwise a
  message pointing at the booking-link placeholder below. Idempotent via
  the same `action_log`-row-before-the-call pattern as RR-7
  (`sms_outbound:{call_id}`). A new `sms_messages` table (Alembic migration)
  logs every outbound/inbound message — a log, not columns on `leads`/
  `calls`, since a lead can have many messages. Inbound replies arrive at
  `/webhook/twilio-sms`, verified against Twilio's real `X-Twilio-Signature`
  HMAC-SHA1 scheme (a different mechanism from Retell's own
  `X-Retell-Signature`); on a valid signature, the message is looked up
  against `leads.phone` and logged, and — the entire scope of "reply
  handling" here — a yes/confirm-looking reply (exact, case-insensitive
  match against a short fixed word list, not an LLM call) marks a matching
  `booked` `Appointment` as `confirmed` (reusing `Appointment.status`, no
  new column needed). Everything else is logged with no further action.
  This is a deliberately minimal, explicitly scoped-down reply handler, not
  a conversational SMS bot — see `app/sms_inbound.py`'s docstring.

  **The booking link is a known, documented placeholder, not a working
  URL.** There is no real booking page built yet (that's RR-10, not started)
  and this project never deploys live (see Deployment policy above) — so a
  genuinely working link can't exist right now. Rather than fabricate one
  that looks real, the base URL is fully configurable via
  `BOOKING_LINK_BASE_URL` (see `.env.example`) with a `?lead_id=<id>` query
  param appended, and is called out here explicitly rather than shipped
  silently: **any link in a RingRoute demo SMS does not currently resolve to
  a real page.**

- Human handoff / escalation (RR-9): a fourth mid-call tool,
  `app/retell_tools.py`'s `/tools/escalate`, wired into the Retell flow as a
  **global node** (`retell/conversation_flow.json`'s `node-escalate`,
  reachable from any point in the script, not one fixed edge — see
  `retell/agent_config.md`) so the agent can hand off to a human the moment
  it genuinely can't help: outside the qualification/booking flow's scope,
  an upset caller, an explicit request for a human, or an ambiguous
  request. Records `calls.escalated`/`calls.escalation_reason` (new
  columns) against the in-progress call and, synchronously (not via the
  later post-call analysis background task), sends a heads-up SMS to a
  configurable `OWNER_PHONE_NUMBER` — reusing the existing
  `app/twilio_client.py`, not a second SMS integration. Idempotent the same
  way as every other tool/webhook endpoint here: one owner alert per call,
  via `action_log`.
- A reliability audit of the full pipeline (RR-9 part 2):
  retry/failed-webhook handling and idempotency were re-checked end to end
  (not just per-integration, which RR-6/7/8 already covered on their own),
  turning up and fixing two real bugs — see **`docs/reliability.md`** for
  the full writeup, what's covered, what isn't, and the two fixes (an
  inbound-SMS webhook that was swallowing unexpected errors into a false
  200, and an unexpected HubSpot-sync failure that could silently poison
  the shared DB session the independent SMS send also used).

- A read-only Next.js dashboard (RR-10): `GET /api/calls` / `GET /api/calls/
  {id}` (`app/dashboard_api.py`) list calls and expose each one's full
  detail — transcript, summary, qualification score, escalation info, the
  associated `Lead`/`Appointment`, and its `sms_messages` history — for the
  `dashboard/` Next.js app (App Router, server-rendered, no client-side
  fetch to the backend, so no CORS setup needed) to read, newest-call-first.
  No auth and no live deploy, matching this repo's existing posture (see
  Deployment policy); fine for a recorded local walkthrough, not for
  exposing publicly. `scripts/seed_demo_data.py` inserts a handful of
  realistic demo rows (a qualified+booked call with an SMS thread, a
  qualified call awaiting self-booking, an unqualified call, an escalated
  call) straight into the DB for exercising the dashboard without a live
  Retell/Twilio pipeline; idempotent, safe to rerun.

Still open, matching the five-step architecture above:

- The booking page the SMS follow-up link is a placeholder for (RR-10 was
  scoped to the calls dashboard only; the booking page itself is a
  separate, not-yet-started task).

## Demo recording (RR-11) — in progress

Everything above was first built and verified against stubbed external
services (see each task's ClickUp comments in
[proj-ringroute](https://app.clickup.com/t/z8tj1hb41t)). Live status:

- **Retell + OpenAI: live-tested.** A real phone call to the Retell number
  went through the whole agent flow: the lead was saved with the caller's
  number, a weekday slot was checked and booked mid-call, and the post-call
  OpenAI analysis scored it as a qualified lead. `scripts/retell_setup.py`
  creates or repoints the Retell agent and number for each session.
- **HubSpot + Twilio: accounts not set up yet.** `scripts/twilio_setup.py`
  is ready to point the Twilio number's SMS webhook at the app.

The step-by-step session runbook (bring-up, the caller's lines, the shot list,
tear-down) is **[`docs/demo-run.md`](docs/demo-run.md)**. Recording needs real
accounts and a human placing the call, so it is never something an agent runs
unattended.

**What has to happen, in order, once this is picked up:**

1. **Stand up temporary infra** so Retell/Twilio can reach this app's
   webhooks — either a short-lived tunnel (ngrok or similar) for a quick
   recording session, or the standard AWS/Terraform bring-up/tear-down
   pattern from `strategies/demo_deployment_strategy.md` if a more durable
   demo environment is wanted. Either way: bring it up only for the
   recording session, tear it back down after — nothing from this repo
   stays live (see Deployment policy above).
2. **Real accounts needed**: a Retell AI account with a provisioned phone
   number and the agent config from `retell/agent_config.json`/
   `conversation_flow.json` actually created via Retell's API or dashboard;
   a Twilio account with a real number (`TWILIO_ACCOUNT_SID`/
   `TWILIO_AUTH_TOKEN`/`TWILIO_FROM_NUMBER`); a HubSpot account (free dev
   tier is fine) with a private app token
   (`HUBSPOT_ACCESS_TOKEN`); an `OPENAI_API_KEY` with real quota.
3. **Place one real inbound call** to the Retell number, playing a realistic
   caller (e.g. the same "leaking water heater" scenario already used in
   `scripts/seed_demo_data.py`, so the recording matches what's already
   documented elsewhere) through to a booked appointment.
4. **Screen-record 60-90 seconds** showing, in order: the call happening
   (Retell dashboard or just audio), the mid-call tools firing (Retell's
   call log showing the tool calls), then — after the call ends — the
   HubSpot contact/note appearing and the confirmation SMS arriving on a
   real phone. The `dashboard/` app (already built, RR-10) is a good way to
   show the call's structured summary/score right after it lands.
5. **Capture the brief's measurable-outcome numbers** from that one real
   call: time from call start to qualification (transcript timestamp of the
   agent confirming details → `call_ended`), time to CRM (call end →
   `Lead.crm_synced_at`), time to SMS (call end → the `sms_messages` row's
   `created_at`), and % completed without a human handoff (trivially 100%
   or 0% from a single test call — worth re-stating that this is one data
   point, not a real completion rate, if this README is ever read by a
   prospective client).
6. **Add the Loom link and the numbers from step 5 here**, and tear the
   temporary infra back down.

Loom link: _not recorded yet_.
Measurable outcomes: _not captured yet — pending step 5 above_.
