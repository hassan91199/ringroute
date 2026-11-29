# RingRoute

An AI voice receptionist for a service business. It answers inbound calls, works out what the caller
needs, books an appointment during the call, then pushes the lead to a CRM and texts the caller a
confirmation.

Built with Retell AI (voice agent), FastAPI and PostgreSQL (backend), OpenAI (post-call analysis),
HubSpot (CRM), Twilio (SMS) and Next.js (dashboard).

The example setup is a fictional plumbing and heating company, "Summit Plumbing & Heating", with
Mon-Fri 9 AM-5 PM Pacific business hours and one-hour slots. The business name and type are settings,
not code.

| Call list | One call: transcript, score, lead, booking, SMS |
|---|---|
| ![Dashboard call list](docs/screenshots/calls-list.png) | ![Call detail](docs/screenshots/call-detail.png) |

The detail screenshot is a real recorded test call made by the developer playing a scripted caller.
The caller's phone number is blurred. The other rows in the list are seeded example data.

## What happens on a call

1. **The agent answers.** A Retell conversation-flow agent greets the caller as the business, asks
   what the problem is and how urgent it is, takes their name and confirms the caller ID as the
   callback number. It turns "Monday at 10" into a real date using the current time and calendar.
2. **Mid-call tools.** The agent calls the backend while the caller is still on the line:
   - `POST /tools/upsert-lead` saves the name and callback number (falling back to caller ID when the
     spoken number isn't usable);
   - `POST /tools/check-availability` checks open one-hour slots for a day;
   - `POST /tools/book-slot` books one. A unique constraint on the slot start time is what actually
     prevents double booking when two calls race for the same slot.
3. **Human handoff.** `POST /tools/escalate` sits on a global node, so the agent can hand off from any
   point (upset caller, asks for a person, out of scope). It flags the call and texts the owner.
4. **Post-call analysis.** When Retell sends `call_ended`, a background task sends the transcript to
   OpenAI (Structured Outputs) and stores a summary, a 0-1 qualification score, a qualified yes/no,
   the service requested and the urgency.
5. **CRM.** A qualified lead is created or updated as a HubSpot contact (matched by email, or by
   phone search when there's no email), with the call summary attached as a note on its timeline.
6. **SMS.** Twilio texts the caller: a confirmation naming the booked time, or a "we'll call you to
   find a time" message. Replies come back to a signed webhook; a "YES" marks the appointment
   confirmed.
7. **Dashboard.** A read-only Next.js app lists calls (newest first) with score and qualified and
   escalated flags, and shows each call's transcript, summary, lead, appointment and SMS thread.

## Architecture

```mermaid
flowchart LR
    Caller((Caller)) -- phone call --> Retell[Retell AI<br/>voice agent]
    Retell -- "mid-call tools<br/>upsert-lead, check-availability,<br/>book-slot, escalate" --> API[FastAPI backend]
    Retell -- "webhooks<br/>call_started, call_ended" --> API
    API <--> DB[(PostgreSQL<br/>calls, leads, appointments,<br/>sms_messages, action_log)]
    API -- "transcript (background task)" --> OpenAI[OpenAI<br/>summary + score]
    API -- "contact + note<br/>(qualified leads)" --> HubSpot[HubSpot CRM]
    API -- "confirmation SMS" --> Twilio[Twilio]
    Twilio -- SMS --> Caller
    Caller -- "reply, e.g. YES" --> Twilio
    Twilio -- "inbound SMS webhook" --> API
    API -- "owner alert on escalation" --> Twilio
    Dashboard[Next.js dashboard] -- "GET /api/calls" --> API
```

Sequence of one booked call:

```mermaid
sequenceDiagram
    participant C as Caller
    participant R as Retell agent
    participant A as FastAPI
    participant O as OpenAI
    participant H as HubSpot
    participant T as Twilio

    C->>R: "My water heater is leaking, can you do Monday at 10?"
    R->>A: /tools/upsert-lead
    R->>A: /tools/check-availability
    R->>A: /tools/book-slot
    R-->>C: "You're booked for Monday at 10 AM"
    R->>A: /webhook/retell (call_ended + transcript)
    A->>O: analyse transcript
    O-->>A: summary, score, qualified
    A->>H: upsert contact, add note
    A->>T: send confirmation SMS
    T-->>C: "This confirms your appointment for Monday..."
```

### Reliability

- Every Retell webhook and tool call is checked against `X-Retell-Signature`, and every inbound SMS
  against `X-Twilio-Signature`.
- An `action_log` table with a unique event key makes replayed webhooks, analysis, CRM sync and SMS
  sends no-ops, so a retried delivery never double-books, double-bills the LLM or double-texts.
- The HubSpot sync and the SMS send are independent: one failing doesn't block the other.
- [`docs/reliability.md`](docs/reliability.md) records an end-to-end audit of retries and idempotency
  that found and fixed two bugs.

### Stack

| Part | Choice |
|---|---|
| Voice agent | Retell AI conversation flow, agent LLM `gpt-4o`, versioned as JSON in [`retell/`](retell/) |
| Backend | Python 3, FastAPI, SQLAlchemy, Alembic, PostgreSQL 16 |
| Post-call analysis | OpenAI Structured Outputs ([`app/post_call_analysis.py`](app/post_call_analysis.py)); model set by `OPENAI_ANALYSIS_MODEL` |
| CRM | HubSpot CRM v3 contacts and notes |
| SMS | Twilio Messages API, signed inbound webhook |
| Dashboard | Next.js App Router, server-rendered, read-only |
| Scheduling | Fixed business-hours policy in [`app/scheduling.py`](app/scheduling.py) (no external calendar) |

`docker-compose.yml` also starts a Redis container; the current code doesn't use it.

## Measured results

From one recorded end-to-end test call on 2026-11-28 (real Retell, OpenAI, HubSpot and Twilio
accounts; a scripted caller reporting a leaking water heater and asking for Monday at 10 AM):

| Measure | Result |
|---|---|
| Call length | 2 min 24 s |
| Hang-up to HubSpot contact + note | **10.3 s** |
| Hang-up to confirmation SMS sent | **10.4 s** |
| Qualification score | 0.98, qualified, booked |

Most of the 10 seconds is the OpenAI analysis call. An earlier test call measured 8.7 s and 8.8 s.
These are single-call measurements, not averages or production figures.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

61 backend tests, all passing. They make no network calls: Retell, OpenAI, HubSpot and Twilio are
faked. Test coverage isn't measured, there are no dashboard tests, and there's no CI pipeline.

## Running it

### Locally, with seeded example data

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env                       # keys can stay empty for this part
docker compose up -d postgres
alembic upgrade head
python -m scripts.seed_demo_data           # 12 example calls over the last two weeks
uvicorn app.main:app --port 8000

cd dashboard && npm install
RINGROUTE_API_BASE_URL=http://127.0.0.1:8000 npm run dev -- -p 3001
```

Open http://localhost:3001. The seeded calls use fictional names, 555-01xx numbers and example.com
emails.

### With live calls

You need a Retell account with a phone number, an OpenAI key, a HubSpot private app or service key
(contacts and notes scopes) and a Twilio number. Put the keys in `.env`, expose port 8000 on a public
HTTPS URL (for example a Cloudflare quick tunnel), then:

```bash
python -m scripts.retell_setup --host https://<public-url> --phone-number +1XXXXXXXXXX
python -m scripts.twilio_setup --host https://<public-url>
PUBLIC_BASE_URL=https://<public-url> uvicorn app.main:app --port 8000
```

`retell_setup` creates the conversation flow, creates or updates the agent and binds the number.
`twilio_setup` points the Twilio number's SMS webhook at the app. Run both again whenever the public
URL changes. [`docs/demo-run.md`](docs/demo-run.md) has the full session runbook: bring-up, a caller
script, what to check after the call, the SQL for the timings, and teardown.

Other scripts: `scripts/reset_demo_db.py` wipes call data and reseeds (local databases only);
`scripts/seed_hubspot_demo.py` mirrors the seeded leads into HubSpot and `--delete` removes exactly
those again.

## Project layout

```
app/            FastAPI app: webhooks, mid-call tools, analysis, HubSpot, Twilio, dashboard API
alembic/        database migrations
retell/         Retell agent and conversation flow (JSON) and a walkthrough of the flow
scripts/        Retell/Twilio setup, demo seeding and reset
dashboard/      Next.js dashboard
tests/          pytest suite
docs/           runbook, reliability audit, screenshots
```

## Limits

- Not deployed and not in production use. It has run end to end from a local machine through a
  temporary tunnel; nothing here stays running or publicly reachable.
- Scheduling is a fixed business-hours rule set, not Google or Outlook Calendar.
- There's no booking page. When `BOOKING_LINK_BASE_URL` isn't set, the SMS leaves the link out and
  says the team will call instead.
- A failed HubSpot sync or SMS send is logged but not retried: the idempotency row is written before
  the external call, so a later retry is skipped.
- The dashboard has no authentication and is meant for local use. Times render in the server's
  timezone.
- Inbound calls only; no outbound calling or campaigns. Single business, not multi-tenant.
- On a Twilio trial account, messages carry Twilio's trial prefix and replies from numbers outside the
  US may not reach the app.
- Retell's API can't update a conversation flow that uses shared tools, so each `retell_setup` run
  creates a new flow and repoints the agent at it.
