# RingRoute

RingRoute is an AI voice-agent portfolio demo: an AI receptionist / lead-qualification
agent for a service business (e.g. a contractor, clinic, or salon) that handles inbound
calls, qualifies the caller, books them, and follows up automatically.

Full product brief: ClickUp task
[z8tj1hb41t](https://app.clickup.com/t/z8tj1hb41t) — "Portfolio demo: AI voice agent
for inbound/outbound calls".

## Target architecture

The system this repo is building toward works in five steps:

1. **Inbound call handling** — a voice AI platform (Retell AI or Vapi — not yet chosen)
   answers the call and runs a scripted qualification flow with the caller.
2. **Mid-call tool use** — the voice agent calls out to a FastAPI backend over
   webhooks to check availability, create or update a lead record, and book a slot.
3. **Post-call processing** — the call transcript and a structured summary are saved
   to PostgreSQL, the lead is pushed to a CRM (not yet chosen), and a 2-way SMS
   follow-up with a booking link goes out via Twilio.
4. **Human handoff** — the agent escalates to a human whenever it's unsure, and an
   action log ensures the same lead is never processed twice.
5. **Dashboard** — a small Next.js app lists calls, and shows each call's transcript,
   qualification score, and status.

Target stack: Python/FastAPI, PostgreSQL, Redis (queue/idempotency), Next.js,
Retell or Vapi, Twilio (SMS + SIP), OpenAI/Claude for post-call summary/scoring, one
CRM API, Docker.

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
  lands with a transcript, a Claude tool-use call generates a structured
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
  from Claude's own structured judgment, not re-derived from
  `qualification_score` or parsed back out of `calls.summary`) — only
  qualified leads get pushed. Upserts a HubSpot contact by email (falling
  back to phone) via HubSpot's own `batch/upsert` endpoint, then attaches
  the call summary/service/urgency as a Note engagement. Idempotent two
  ways: an `action_log` row keyed by call id stops the same call's sync
  from running twice, and HubSpot's upsert-by-email-or-phone stops a
  returning lead's *different* call from creating a duplicate contact. On
  success, sets `Lead.hubspot_contact_id`/`crm_synced`/`crm_synced_at`.

Still open, matching the five-step architecture above:

- Twilio SMS follow-up.
- The Next.js dashboard.
