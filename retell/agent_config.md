# Retell agent config — inbound qualification + booking flow (RR-4 / RR-5)

This is the scripted inbound flow for RingRoute's receptionist agent: a
generic service business (contractor, clinic, salon, etc.). RR-4 built the
greet → qualify → collect structure with no tool calls at all. RR-5 (this
update) adds three mid-call tools — availability check, lead upsert, and
slot booking — as `function` nodes wired into that same structure; the
greet/qualify/collect nodes from RR-4 are otherwise untouched.

## Files in this directory

- `agent_config.json` — the Retell **Agent** object (voice, webhook
  subscription, call-handling limits, post-call analysis fields). Matches
  the request body of `POST /create-agent`
  (<https://docs.retellai.com/api-references/create-agent>).
- `conversation_flow.json` — the Retell **Conversation Flow** (the actual
  node graph/script below). Matches the request body of
  `POST /create-conversation-flow`
  (<https://docs.retellai.com/api-references/create-conversation-flow>).

Both schemas were fetched live from Retell's docs while writing this, not
guessed from memory — see "Docs consulted" below.

To actually stand this up (not done here — no live Retell account in this
task's scope): `POST /create-conversation-flow` first, copy the
`conversation_flow_id` it returns into `agent_config.json`'s
`response_engine.conversation_flow_id`, then `POST /create-agent`, then set
`webhook_url` to wherever `/webhook/retell` is actually reachable.

## The flow, in plain language

1. **Greeting + reason for call** (`node-greeting`) — the agent introduces
   itself as the virtual receptionist for `{{business_name}}` and asks what
   the caller needs. Based on the answer it branches three ways:
   - a real, plausible service need → go collect details
   - obviously not a fit (wrong number, solicitor, unrelated ask) → the
     unqualified branch
   - unclear → one clarifying question (`node-clarify-need`), after which an
     unclear answer is also treated as unqualified rather than looping
     forever
2. **Collect name + callback number** (`node-collect-contact`)
3. **Collect service needed** (`node-collect-service-details`)
4. **Collect urgency/timeline** (`node-collect-urgency`) — emergency / this
   week / flexible / just researching
5. **Extract structured variables** (`node-extract-variables`, an
   `extract_dynamic_variables` node) — turns the free-form conversation into
   `caller_name`, `callback_number`, `service_needed`, `urgency`
6. **Save the lead** (`node-upsert-lead`, RR-5 `function` node) — calls the
   `upsert_lead` tool (→ `POST /tools/upsert-lead`) so the lead exists in the
   database even if the call drops before the end of the script
7. **Confirm** (`node-confirm`) — reads the captured details back to the
   caller once, and loops back to step 2 if the caller corrects something
   (which re-runs steps 5-6, so the saved lead picks up the correction too)
8. **Offer to schedule now** (`node-offer-scheduling`, RR-5) — once details
   are confirmed, asks whether the caller wants a specific appointment time
   booked on this call, or would rather just have a team member follow up:
   - caller wants to schedule → **ask preferred time**
     (`node-ask-preferred-time`) → **check availability**
     (`node-check-availability`, RR-5 `function` node, calls
     `check_availability` → `POST /tools/check-availability`) → if free,
     **confirm before booking** (`node-confirm-booking`) → **book slot**
     (`node-book-slot`, RR-5 `function` node, calls `book_slot` →
     `POST /tools/book-slot`) → if that succeeds, **booked closing**
     (`node-closing-booked` → `node-end-qualified`); if either the
     availability check or the booking attempt comes back unavailable,
     **offer an alternative** (`node-offer-alternative`) either loops back to
     ask for a different time or falls through to the no-booking closing
   - caller doesn't want to schedule now → straight to the no-booking
     closing
9. **Close** — one of three end states, all via `node-end-qualified` or
   `node-end-unqualified`:
   - booked close (`node-closing-booked`): confirms the day/time that was
     actually booked
   - qualified, not-booked close (`node-closing`): thanks the caller, says a
     human will follow up, does **not** promise a specific time (no
     appointment exists on this path)
   - unqualified close (`node-unqualified`): politely says this isn't
     something the line can help with, no arguing with the caller

A `global_prompt` on the flow is the hard constraint that applies to every
node: never state, imply, or confirm a specific slot is open or booked
unless a tool call actually said so on *this* call, never quote a price, and
only call `book_slot` after `check_availability` confirmed the exact slot
and the caller agreed to it.

## Mid-call tool calling (RR-5)

Three tools, defined once in the flow's top-level `tools` array and each
referenced by one `function` node via `tool_id` + `tool_type: "shared"`:

| Tool (`tools[].name`) | Node | Endpoint |
|---|---|---|
| `check_availability` | `node-check-availability` | `POST /tools/check-availability` |
| `upsert_lead` | `node-upsert-lead` | `POST /tools/upsert-lead` |
| `book_slot` | `node-book-slot` | `POST /tools/book-slot` |

All three `url`s are the same `REPLACE_WITH_DEPLOYED_HOST` placeholder used
elsewhere in this repo for "not deployed in this task" — see the
Deployment policy in the top-level README.

### Request/response contract (confirmed from Retell's docs, not guessed)

Fetched live from
<https://docs.retellai.com/build/conversation-flow/custom-function>:

- **Request body** (default mode — these tools do *not* set the "args only"
  option, since `upsert_lead`/`book_slot` need `call.call_id` to find the
  right `Call` row): `{"name": "<tool name>", "call": {"call_id": "...",
  ...other call fields...}, "args": {<the tool's declared parameters>}}`.
  GET/DELETE would send an empty body with args as query params instead —
  not used here, all three tools are POST.
- **Headers**: `Content-Type: application/json`, plus `X-Retell-Signature`,
  which the docs describe as "an HMAC-SHA256 signature of the request
  body... verify with `retell.verify(raw_body, api_key, signature)`" — the
  same header name and the same SDK `verify()` entrypoint documented for the
  general call-lifecycle webhook at
  <https://docs.retellai.com/features/secure-webhook> (used by
  `app/retell_webhook.py`, RR-4). The custom-function page doesn't spell out
  the byte-for-byte construction itself, but naming the same header and the
  same verify() call as the page that does is enough to treat it as the same
  scheme rather than invent a second one — so `app/retell_tools.py` reuses
  `app.retell_webhook.verify_signature()` as-is. **This is a deliberate
  deviation from this task's original assumption** that mid-call tool calls
  "likely don't need the same HMAC signature verification scheme" — the docs
  say otherwise, so the code follows the docs.
- **Response**: any 2xx status (200-299) is success; anything else (4xx/5xx,
  timeout, network error) is surfaced to the agent as a tool failure. The
  body can be a plain string or a JSON object; a JSON object's fields are
  also readable via each tool's `response_variables` (dot-path →
  dynamic-variable-name map) for use in later prompts/transition
  conditions. All three endpoints here return a JSON object — e.g.
  `book_slot`'s `{"booked": true/false, "reason": "...", ...}` — not a bare
  string, so the flow's edges can key off `booked`/`requested_slot_available`
  by name.
- **Timeout**: default 120000ms, configurable 1000-600000ms; all three tools
  here set `timeout_ms: 10000` (10s — generous for a local Postgres query,
  short enough that a hung request doesn't stall the call for 2 minutes).
- **Retries**: default `max_retry: 0`; left at 0 here. The docs warn retries
  should only be enabled for idempotent endpoints — `book_slot` is
  explicitly not idempotent-safe to retry blindly (a lost response after a
  successful insert would make a retry look like a conflict, which is the
  safe failure direction, but still not something to turn on without
  thinking it through further), so all three are left non-retrying for
  consistency and simplicity.
- One thing the docs fetch *didn't* fully disambiguate: both the function
  node schema and the custom-tool schema list similar-looking
  `speak_during_execution`/message fields. To avoid guessing at an
  unconfirmed node-vs-tool interaction, this flow sets those fields only on
  the tool objects (the fetch that was unambiguously about the `CustomTool`
  schema), and leaves the `function` nodes themselves minimal (`tool_id`,
  `tool_type`, `wait_for_result`).

### Why `tool_type: "shared"`

The create-conversation-flow API reference confirms a root-level `tools`
array exists on the flow, described as "Tools available in the conversation
flow," separate from `nodes`, with each item keyed by `tool_id`. The
function node's `tool_type` enum is `local` or `shared`; since these three
tools are defined once at the flow root and referenced by node, `"shared"`
is the fitting value — the docs don't spell out the local/shared contrast
beyond the enum existing, so this is a reasoned inference from the
confirmed root-`tools`-array structure, not a direct quote.

## Mid-call tool endpoints and scheduling policy

See `app/retell_tools.py` (the three endpoints), `app/scheduling.py` (the
fixed business-hours policy: Mon-Fri, 9:00 AM-5:00 PM
`America/Los_Angeles`, 60-minute slots — matches this agent's `timezone` in
`agent_config.json`), and `app/models.py`'s `Appointment` table (new in
RR-5, via the `2a0a6d8cb2a7_create_appointments_table` migration). Full
request/response shapes and example output are in those files' docstrings.
RR-5 was verified locally against docker-compose Postgres with a throwaway
script (not committed — scratchpad only, per this task's verification
approach) that applies/reverts the migration and exercises all three
endpoints, including a true concurrent double-booking attempt.

## Post-call structured data

`agent_config.json`'s `post_call_analysis_data` asks Retell to extract the
same four fields again (plus the built-in `call_summary` /
`call_successful` / `user_sentiment` presets) from the finished call, which
arrive on the `call_analyzed` webhook event as `call.call_analysis`. The
in-call `extract_dynamic_variables` node and this post-call analysis serve
different purposes: the in-call one is what lets the agent read the details
back to the caller for confirmation; the post-call one is what the webhook
receiver actually persists (see `app/main.py`), since a `call_analysis`
object on `call_analyzed` is guaranteed to exist for both phone and web
calls regardless of how the in-call variable extraction went.

## Docs consulted (fetched live)

- <https://docs.retellai.com/api-references/create-agent> — Agent object
  schema (`response_engine`, `voice_id`, `webhook_url`/`webhook_events`,
  `voicemail_option`, `post_call_analysis_data`, etc.)
- <https://docs.retellai.com/api-references/create-conversation-flow> — the
  conversation-flow schema (`nodes`, node types, `edges`,
  `transition_condition`, `global_prompt`, etc.)
- <https://docs.retellai.com/api-references/get-call> — the `call` object
  shape used by webhook payloads, including `call_analysis`'s fields
  (`call_summary`, `user_sentiment`, `call_successful`, `custom_analysis_data`,
  `in_voicemail`)
- <https://docs.retellai.com/features/webhook> and
  <https://docs.retellai.com/features/secure-webhook> — see
  `app/retell_webhook.py` for how these were used for signature
  verification (separate from this flow config, documented there to keep
  the two concerns in one place each).
- <https://docs.retellai.com/build/conversation-flow/custom-function> (RR-5)
  — the custom-function request/response contract: body shape
  (`name`/`call`/`args` vs. "args only" mode), the `X-Retell-Signature`
  header and `retell.verify()` entrypoint, response rules (2xx required,
  string or JSON object body, `response_variables` dot-path mapping, 15,000
  character cap), timeout (default 120000ms, range 1000-600000ms), and
  retry behavior (default `max_retry: 0`, exponential backoff with jitter,
  only safe to raise for idempotent endpoints).
- <https://docs.retellai.com/api-references/create-conversation-flow> (RR-5
  re-read) — the `function` node fields (`tool_id`, `tool_type`,
  `wait_for_result`, etc.), the root-level `tools` array and its `NodeTool`/
  `CustomTool` schema (`type: "custom"`, `name`, `url`, `method`,
  `parameters`, `response_variables`, `timeout_ms`, `max_retry`).
- <https://docs.retellai.com/build/conversation-flow/function-node> (RR-5)
  — function-node behavior: trigger timing, "talk while waiting," "wait for
  result," and that a function node is meant to be followed by a
  conversation node that delivers the outcome (reflected in
  `node-closing-booked` / `node-offer-alternative` following
  `node-book-slot`/`node-check-availability`).

`voice_id: "retell-Cimo"` and `model: "gpt-4o"` are placeholder picks from
Retell's documented examples/enums — pick an actual voice and model in the
dashboard (or swap the value here) before ever creating this for real.
