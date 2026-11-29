# RingRoute: Upwork portfolio listing

## Title (60 chars)

AI Voice Receptionist That Books Calls, Syncs HubSpot in 10s

## Skills

1. Conversational AI
2. Python
3. FastAPI
4. HubSpot
5. Twilio API

## Description

I built an AI voice receptionist for a home-services business. A caller rings the number and a Retell AI voice agent answers, asks about the problem and urgency, confirms a callback number, checks open slots and books the appointment during the call through my FastAPI tool endpoints. When the call ends, OpenAI scores the lead and writes a structured summary, the contact and a call note are created in HubSpot, and the caller gets a Twilio SMS confirming the booked time. On a recorded call, the HubSpot record and the SMS landed about 10 seconds after hang-up. The agent can hand off to a human at any point, every webhook is signature-verified and safe to replay, and a Next.js dashboard shows each call's transcript, score, booking and SMS thread. Python, PostgreSQL, 61 automated tests.

## Media, in order

1. `thumbnail.png` (cover)
2. `screenshot-call-detail.png`: the recorded call with transcript, score, booking and SMS
3. `screenshot-calls-list.png`: dashboard list
4. HubSpot contact with the call note (Hassan to capture, see below)
5. Retell call history showing the tool calls (Hassan to capture, see below)
6. The recorded video (HQ holds it)

## Screenshots that need Hassan's logged-in browser

Agents can't sign in to HubSpot or Retell. Capture at 1920x1080 and save into this folder:

- `screenshot-hubspot-contact.png`: HubSpot > CRM > Contacts > John Carter. Show the contact record with the
  call-summary note on the timeline. Blur or crop the Phone property and the "Callback:" number in the note.
- `screenshot-retell-call.png`: Retell dashboard > Call History > the 2:24 call on Nov 28. Show the
  transcript with the `upsert_lead`, `check_availability` and `book_slot` tool calls. Blur the "From"
  number and any number in the transcript. Don't show the API Keys page or the browser address bar.
