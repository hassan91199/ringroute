# Demo infrastructure teardown checklist (RR-11)

Everything below is an account action for Hassan, done in each provider's web console. Agents don't
release numbers or revoke keys. Do the sections in order. Section 1 can be done now. Sections 2-5 wait
until nothing else needs the accounts (see "What has to wait").

## State on 2026-11-30 (checked by API, read-only)

| Thing | Points at | Status |
|---|---|---|
| Cloudflare quick tunnel | local app | **Stopped.** The URL now returns 530. A quick tunnel has no account, so there is nothing to delete. |
| Local API, dashboard, Postgres, Redis | - | **Stopped.** Nothing listens on 8000, 3001, 5432 or 6379. The Docker volume still holds the demo data. |
| Retell number +1 227 231 9873 | inbound calls go to agent `agent_c579ba660342da33d80478a59b` | **Still live.** Anyone who calls it reaches the agent and uses Retell minutes. The tools fail because the tunnel is dead. |
| Retell agent and flow | webhook and tool URLs on the dead tunnel host | Inert without the tunnel. |
| Twilio number (+1 227 …16) | SMS webhook on the dead tunnel host; voice on Twilio's default demo URL | Trial account, active, about $11.03 of trial credit left. |

The only thing that can still run up a bill is the Retell number answering calls.

## What has to wait

- **Portfolio screenshots.** `screenshot-retell-call.png` needs the Nov 28 call in Retell Call History.
  `screenshot-hubspot-contact.png` needs John Carter's HubSpot contact. Take both before sections 2-4.
- **Any re-recording** needs all four accounts, both numbers and the keys. Decide whether the current
  video is final before releasing anything.
- **README polish and the architecture diagram (RR-11 step 3)** need no accounts. They don't block teardown.

## 1. Now: stop the Retell number answering (no data loss)

Retell dashboard (dashboard.retellai.com) > **Phone Numbers** > +1 (227) 231-9873 > set the inbound agent
to none and save. The number stays, so it can be rebound for a re-record with
`python -m scripts.retell_setup --host <url> --phone-number +12272319873`.
(Skip this if you go straight to section 2.)

## 2. Release the numbers

- **Retell:** Phone Numbers > +1 (227) 231-9873 > the delete/release option. Released numbers can't be
  recovered; a re-record would need a new number and a rerun of `scripts/retell_setup.py`.
- **Twilio:** Console (console.twilio.com) > Phone Numbers > Manage > **Active numbers** > the 227 number >
  **Release this number** (bottom of the page). On a trial account it costs nothing to keep, but releasing
  removes the dead SMS webhook too.

## 3. HubSpot demo data

- Seeded contacts (the 9 fictional ones): from this repo, with Postgres up, run
  `python -m scripts.seed_hubspot_demo --delete`. It deletes exactly the 9 contacts and 9 notes it created,
  using the ids in `scripts/.hubspot_demo_seed.json`. Alternatively, keep them, since they're fictional
  example.com contacts.
- John Carter (the recorded call; holds Hassan's real number in the phone property and in the note): CRM >
  Contacts > John Carter > Actions > **Delete**.
- The two HubSpot sample contacts (Brian Halligan, Maria Johnson) came with the account; leave them or
  delete them the same way.

## 4. Revoke or rotate keys

Do this last, because the HubSpot delete in section 3 needs the HubSpot key.

- **Retell:** dashboard > **Settings > API Keys** > delete the key used in `.env` (the one with the
  "webhook" badge). Create a new one only if a re-record is planned.
- **OpenAI:** platform.openai.com > **Settings > API keys** > revoke the RingRoute key. Optionally set a
  monthly budget limit under Settings > Limits.
- **HubSpot:** Settings (gear) > **Integrations > Service keys** (or **Private apps**, depending on the
  account) > the RingRoute key > Delete.
- **Twilio:** Console > **Account > API keys & tokens**. The primary auth token can't be deleted: create a
  secondary token, **promote** it, and the old one stops working. Closing the account (section 5) also kills it.
- Then clear the values in the local `.env` (it's gitignored and was never committed).

## 5. Accounts

- **Retell:** with no number and no calls, it should cost nothing (pay as you go). Keep the account if
  voice-agent work is likely, or delete it under Settings. Call History holds the test calls, with
  Hassan's voice and number; delete those calls if they shouldn't stay.
- **Twilio:** a trial account is never billed. Leave it, or close it under Account > General settings >
  **Close account**.
- **HubSpot free CRM and OpenAI:** no standing cost once the keys are gone.
- **Local:** `docker compose down -v` deletes the Postgres volume, which holds Hassan's number from the
  recorded call. Re-seed with `scripts/reset_demo_db.py` if needed.

## Rough monthly costs if left as is (from memory of public pricing; check the billing pages)

- Retell number: about $2/month, plus about $0.07 to $0.10 per minute for any call it answers.
- Twilio trial number: billed against trial credit only, no real money.
- HubSpot free CRM, Cloudflare quick tunnel: $0.
- OpenAI: usage only; nothing runs without the app.
