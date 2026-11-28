# Running a live demo session (RR-11)

How to bring the full pipeline up for one recorded test call, run the call, and
tear everything down again. Nothing here stays running after the session (see
the Deployment policy in the README).

## 1. Bring it up

```bash
docker compose up -d postgres redis
.venv/bin/alembic upgrade head
.venv/bin/python -m scripts.reset_demo_db          # wipe old test calls, reseed the 4 demo rows
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
~/.local/bin/cloudflared tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:8000
```

The tunnel prints a `https://<random>.trycloudflare.com` URL. Each run gets a
new one. If the tunnel times out on start ("failed to request quick Tunnel"),
rerun it; Cloudflare's quick-tunnel service is sometimes slow to answer.

Then point everything at that URL:

```bash
H=https://<random>.trycloudflare.com
curl -s $H/health                                   # {"status":"ok"}
.venv/bin/python -m scripts.retell_setup --host $H   # new flow, same agent and number
.venv/bin/python -m scripts.twilio_setup --host $H   # SMS replies -> /webhook/twilio-sms
```

Set `PUBLIC_BASE_URL=$H` in `.env` and restart uvicorn, so the Twilio signature
check uses the public URL Twilio called rather than `127.0.0.1`.

Start the dashboard in another terminal and open http://localhost:3001:

```bash
cd dashboard && RINGROUTE_API_BASE_URL=http://127.0.0.1:8000 npx next dev -p 3001
```

## 2. The call (what the caller says)

Call the Retell number. Business hours are Mon-Fri, 9 AM-5 PM Pacific, one-hour
slots, so ask for a weekday time.

| Agent asks | Caller says |
|---|---|
| How can I help? | "My water heater is leaking, there's water all over the garage floor." |
| Name, and is this number the best one? | "It's John Carter, and yes, this number's fine." |
| More about the problem | "It's a 40-gallon gas heater, leaking from the bottom." |
| How urgent? | "Pretty urgent. Can you book me in Monday at 10 AM?" |
| Read-back of details | "Yes, that's all correct." |
| Monday the [date] at 10, shall I book it? | "Yes please." |

Hang up after the agent confirms the booking. About 60 seconds of talk.

## 3. What to record, in order (60-90 seconds)

1. The call itself (screen of the phone, or Retell's live call view) - 0:00-0:50.
2. Retell's call log for that call, showing the `upsert_lead`,
   `check_availability` and `book_slot` tool calls.
3. The confirmation SMS arriving on the phone.
4. HubSpot: the new contact with the call-summary note on its timeline.
5. The RingRoute dashboard: the call at the top of the list, then its detail
   page (summary, qualification score, booked appointment, SMS thread).

Optional: reply "YES" to the SMS and refresh the dashboard; the appointment
moves from `booked` to `confirmed`.

## 4. Numbers for the README

From the database after the call:

```sql
select c.started_at, c.ended_at, l.crm_synced_at,
       (select min(created_at) from sms_messages s where s.call_id = c.id and s.direction = 'outbound') as sms_at
from calls c join leads l on l.call_id = c.id
order by c.id desc limit 1;
```

Time to CRM = `crm_synced_at - ended_at`. Time to SMS = `sms_at - ended_at`.

## 5. Tear it down

Stop the tunnel and uvicorn (Ctrl-C), then `docker compose stop`. The Retell
agent and numbers stay on the accounts but point at a dead URL until the next
session's setup scripts run.
