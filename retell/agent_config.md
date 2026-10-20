# Retell agent config — inbound qualification flow (RR-4)

This is the scripted inbound qualification flow for RingRoute's receptionist
agent: a generic service business (contractor, clinic, salon, etc.). It only
greets the caller, figures out whether they're a fit, and collects enough
information for a human to follow up. **It does not check availability,
book anything, or call any tool** — that's RR-5.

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
6. **Confirm** (`node-confirm`) — reads the captured details back to the
   caller once, and loops back to step 2 if the caller corrects something
7. **Close** — either:
   - qualified close (`node-closing` → `node-end-qualified`): thanks the
     caller, says a human will follow up, explicitly does **not** offer a
     specific time or promise availability, or
   - unqualified close (`node-unqualified` → `node-end-unqualified`):
     politely says this isn't something the line can help with, no
     arguing with the caller

A `global_prompt` on the flow is the hard constraint that applies to every
node: never check availability, never quote a price, never invoke a
booking/scheduling tool (none exists on this call), and defer all of that to
"a team member will follow up."

## Why no tool-calling nodes

Retell's conversation-flow schema has dedicated node types for anything that
calls out (`function`, `code`, `mcp`, `transfer_call`, `sms`, `agent_swap`).
None of those appear in `conversation_flow.json` — every node is either a
plain `conversation` node (just talks) or `extract_dynamic_variables` (parses
what was already said) or `end`. That's deliberate: RR-5 owns
availability/lead-upsert/booking tool calls, not this task.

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

`voice_id: "retell-Cimo"` and `model: "gpt-4o"` are placeholder picks from
Retell's documented examples/enums — pick an actual voice and model in the
dashboard (or swap the value here) before ever creating this for real.
