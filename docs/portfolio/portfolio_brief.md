# RingRoute: portfolio brief

Source of truth for the facts. Every number here comes from this repo, its database rows from the recorded
call, or a command run on 2026-11-29. Do not add numbers that are not here: test coverage was NOT measured,
and there is no completion rate, cost per call or client usage to quote.

- Repo: https://github.com/hassan91199/ringroute (**private**: proposals cannot say "see the repo")
- Status: built, tested, run end to end on real Retell, OpenAI, HubSpot and Twilio accounts from a laptop
  through a temporary tunnel. No deployment, no CI. Shown through a recorded walkthrough and screenshots.
- ClickUp: RR-1 to RR-11 in `proj-ringroute` (brief: z8tj1hb41t).

## One-line pitch

An AI voice receptionist for a service business: it answers the phone, qualifies the caller, books a slot
during the call, then pushes the lead to HubSpot and texts the caller a confirmation within about 10 seconds
of hang-up.

## What it does, end to end

1. **Call.** A caller rings a Retell AI phone number. A Retell conversation-flow agent (`retell/`) greets
   them as the business, asks what's wrong and how urgent it is, and confirms the caller ID as the callback
   number. It turns relative days ("Monday at 10") into real dates.
2. **Mid-call tools.** The agent calls the FastAPI backend during the call: `/tools/upsert-lead` saves the
   name and number, `/tools/check-availability` checks a Mon-Fri 9-5 one-hour-slot calendar, and
   `/tools/book-slot` books it. A unique constraint on the slot start time is the real double-booking guard.
   `/tools/escalate` is a global node the agent can jump to from anywhere (upset caller, asks for a human,
   out of scope); it flags the call and texts the owner.
3. **Post-call analysis.** On `call_ended`, the transcript goes to OpenAI (Structured Outputs), which returns
   a summary, a 0-1 qualification score, a qualified yes/no, service and urgency. Runs as a background task.
4. **CRM.** A qualified lead is created or updated in HubSpot (by email, or by phone search when there is no
   email), and the call summary is attached as a Note on the contact's timeline.
5. **SMS.** Twilio texts the caller: a confirmation naming the booked time, or a "we'll call you to find a
   time" message. Inbound replies hit a signature-verified webhook; a "YES" marks the appointment confirmed.
6. **Dashboard.** A Next.js app lists calls (newest first) with score, qualified and escalated flags, and a
   detail page with transcript, summary, lead, appointment and SMS thread.

Reliability: Retell (`X-Retell-Signature`) and Twilio (`X-Twilio-Signature`) signatures are verified on
every webhook and tool call. An `action_log` table with a unique key makes replayed webhooks, analysis, CRM
sync and SMS sends no-ops. `docs/reliability.md` records an end-to-end audit that found and fixed two bugs.

## Architecture and stack

- Voice: Retell AI conversation flow (agent LLM `gpt-4o`), versioned as JSON in `retell/` and pushed with
  `scripts/retell_setup.py` (creates the flow, points the agent at it, binds the number).
- Backend: Python, FastAPI, SQLAlchemy, Alembic migrations, PostgreSQL. Redis and Postgres via
  docker compose.
- LLM: OpenAI Structured Outputs for post-call analysis (`app/post_call_analysis.py`).
- CRM: HubSpot CRM v3 API (contacts, notes, v4 associations) with a private app token.
- SMS: Twilio Messages API out, signed webhook in.
- Dashboard: Next.js App Router, server-rendered, read-only API (`/api/calls`, `/api/calls/{id}`).
- Diagram: Mermaid sequence diagram in `README.md`.

## Measured numbers (one recorded call, 2026-11-28, from the database)

- Call length: 2 min 24 s (scripted caller asking for a leaking water heater fix, booked Monday 10 AM).
- Hang-up to HubSpot contact + note: **10.3 s**. Hang-up to SMS sent: **10.4 s**. Most of that is the
  OpenAI analysis call. An earlier test call measured 8.7 s and 8.8 s.
- Qualification score on that call: 0.98, qualified.
- Tests: **61** automated backend tests (pytest), all passing, no network (Retell, OpenAI, HubSpot and
  Twilio are faked). Coverage not measured. No frontend tests. No CI.

These are single-call measurements, not averages and not production metrics.

## What is real versus staged

Real:
- The phone call, the Retell agent and its tool calls, the booking row, the OpenAI analysis, the HubSpot
  contact and note, and the SMS that arrived on a real phone. All on real accounts.

Staged:
- The caller was Hassan role-playing "John Carter" from a script (`docs/demo-run.md`). The business
  ("Summit Plumbing & Heating") is fictional.
- The other 12 dashboard rows and the other 9 HubSpot contacts are seeded (`scripts/seed_demo_data.py`,
  `scripts/seed_hubspot_demo.py`): fictional names, 555-01xx numbers, example.com emails.
- Twilio is a trial account, so the SMS arrives with Twilio's trial-account prefix, and replies from a
  non-US number can't reach it. The "YES to confirm" path is tested in code, not shown live.
- The app ran on a laptop behind a Cloudflare quick tunnel for the session. Nothing is deployed.
- The calendar is a fixed business-hours policy in code, not Google or Outlook Calendar.

## Limits: do not overclaim

- Not deployed, not used by any client, no traction. Don't say "shipped", "in production" or "live".
- One recorded call is the evidence for the timings. No volume, uptime, cost or completion-rate figures.
- No calendar integration, no booking page (an SMS link is left out when no booking URL is configured), no
  outbound calling, no multi-tenant setup, no auth on the dashboard.
- Escalation was tested in code and in the flow design; it wasn't part of the recorded call.

## Honest gaps

- A failed HubSpot sync or SMS send is logged and not retried: the idempotency row is written before the
  external call, so a retry is skipped.
- Coverage isn't measured and there's no CI pipeline.
- Times on the dashboard render in the server's timezone.
- Retell can't update a flow that uses shared tools, so each setup run creates a new flow version.

## Screenshots and media (this folder)

- `thumbnail.png` (1280x720): cover image.
- `screenshot-calls-list.png` (1920x1080): dashboard list, recorded call on top, seeded history below.
- `screenshot-call-detail.png` (1920x1080): the recorded call: transcript, 0.98 score, lead, Monday 10 AM
  booking, SMS. The caller's real number is replaced with a blurred placeholder.
- HubSpot contact and Retell call history screenshots: need a logged-in browser, see the Upwork listing file.
