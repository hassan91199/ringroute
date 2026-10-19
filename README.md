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

Early scaffold plus a Postgres schema. The `calls`, `leads`, and `action_log` tables
(with Alembic migrations) are in place; webhook handling, Retell/Vapi integration, CRM
sync, and SMS logic are not implemented yet. Two product decisions are still open and
deliberately unmade here:

- Which voice AI platform to build on (Retell AI vs. Vapi).
- Which CRM to integrate with.

Both are pending a follow-up pass once a direction is picked.
