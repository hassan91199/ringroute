"""Real post-call analysis for RingRoute (RR-6).

Replaces the RR-4 placeholder — which just mapped Retell's own generic
``call_analysis.call_successful`` boolean onto ``calls.qualification_score``
— with a structured summary and qualification score generated ourselves from
the raw transcript, via an OpenAI Structured Outputs call. This reflects what *this*
business actually cares about (per the qualification flow documented in
``retell/agent_config.md``/``retell/conversation_flow.json``: caller name,
callback number, service needed, urgency, whether a slot was booked), rather
than Retell's one-size-fits-all success flag.

## Trigger point: ``call_ended``, not ``call_analyzed``

``app/retell_webhook.py``'s ``call_ended`` handler already saves
``call.transcript`` (confirmed present on that event back in RR-4). That is
the only input this module needs, so analysis runs there, as soon as the
transcript exists — not on the later ``call_analyzed`` event, which carries
Retell's *own* analysis (``call.call_analysis``) and is the thing this task
is explicitly replacing. Waiting for ``call_analyzed`` would make our own
scoring pipeline depend on Retell's analysis pipeline actually running and
mean an extra round of webhook latency for no benefit, since nothing on
``call_analyzed`` is needed here. ``call_analyzed`` is still accepted and
deduplicated by the webhook (so it doesn't log as "unhandled" or break a
subscription that includes it) — it just no longer writes anything into
``calls.summary``/``calls.qualification_score``; see ``app/main.py``.

## Sync vs. background

The LLM call runs via ``fastapi.BackgroundTasks`` (scheduled in
``app/main.py``, executed by ``run_call_analysis`` below) rather than inline
in the webhook handler, so a slow/rate-limited OpenAI request never holds
open Retell's webhook response (Retell expects a prompt bare 2xx and retries
on timeout, which would otherwise risk *more* duplicate deliveries, not
fewer). It also runs instead of a Redis-backed queue/worker: for this demo's
scope, a true queue buys durability across process restarts and independent
retry scheduling, at the cost of a worker process, task (de)serialization,
and its own failure monitoring — complexity this single-process demo doesn't
need. The existing ``action_log`` idempotency gate (below) already prevents
double-processing on a replayed webhook, which was the actual correctness
requirement; a crash mid-analysis just leaves ``summary``/
``qualification_score`` unset, same as if the LLM call had never run, and
isn't retried automatically. That's an acceptable, documented tradeoff here,
not an oversight — the same tradeoff the existing ``call_started``/
``call_ended`` field updates already make (they too run only once, right
after the ``action_log`` row commits, with no automatic retry of the DB
write itself).

## Idempotency

No new mechanism: this reuses the ``action_log`` unique-constraint pattern
already in ``app/retell_webhook.py``. The ``(retell_call_id, event)`` row is
inserted *before* ``_apply_event`` runs, so a retried ``call_ended``
delivery never reaches the point where the background analysis task gets
scheduled — the duplicate is caught by the ``uq_action_log_external_event_id``
constraint first. Nothing here re-checks "have I already analyzed this
call": that's deliberate, since the single existing gate already covers it
and a second check would just be the same guarantee reimplemented twice.

## Structured output mechanism: OpenAI Structured Outputs, not free-text JSON

The call uses Chat Completions with ``response_format={"type":
"json_schema", "json_schema": {"name": ..., "strict": True, "schema":
...}}``. Per OpenAI's current Structured Outputs guide
(developers.openai.com/api/docs/guides/structured-outputs) and the installed
``openai`` SDK's ``chat.completions.create`` signature: with ``strict:
True`` the API constrains generation so ``message.content`` is JSON that
validates against the schema (every property in ``required``,
``additionalProperties: false`` on every object, nullable fields as
``["string", "null"]`` unions) — not "ask nicely for JSON and hope
``json.loads`` succeeds downstream." ``minimum``/``maximum`` are supported
keywords for non-fine-tuned models, so the schema is unchanged from the
original; ``CallAnalysis.from_tool_input`` still clamps the score
client-side as a cheap safety net. If the model declines, the message
carries a ``refusal`` string instead of ``content``, and a response cut off
by the token limit has ``finish_reason == "length"``; both raise
``CallAnalysisError``.

## RR-7: HubSpot sync chained onto the end of this run

``run_call_analysis`` also persists the new ``calls.is_qualified_lead``
column (the model's own boolean, not re-derived from ``qualification_score``
or the rendered summary text) and, right after committing it, calls
``app.hubspot_sync.sync_lead_to_hubspot`` with the same ``CallAnalysis``
object. See that module's docstring for the qualification gate, the two
idempotency layers, and what gets pushed to HubSpot and how.

## RR-8: SMS follow-up chained onto the end of this run too, independently

Right after the HubSpot sync attempt (success or failure), ``run_call_
analysis`` also calls ``app.sms_outbound.send_sms_for_call`` with the same
``CallAnalysis`` object, in its own ``try/except`` — not nested inside the
HubSpot ``try/except``, and not gated on HubSpot sync having succeeded.
HubSpot and Twilio are separate integrations with separate failure domains
(a bad/missing ``HUBSPOT_ACCESS_TOKEN`` has no bearing on whether Twilio can
send a text, and vice versa); making one depend on the other's outcome
would be an arbitrary coupling this task doesn't ask for and the existing
"chain an independent side-effect off this run" precedent (HubSpot sync
itself) argues against. See ``app.sms_outbound``'s docstring for the
qualification/phone gates, message composition, and idempotency.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass

from app.db import SessionLocal
from app.models import Call

logger = logging.getLogger("ringroute")

# Default is OpenAI's cheapest current small model that supports Structured
# Outputs (gpt-5-mini is listed as deprecated in OpenAI's model docs).
# Overridable via env without touching code.
OPENAI_MODEL = os.environ.get("OPENAI_ANALYSIS_MODEL", "gpt-6-luna")

# Reasoning models count hidden reasoning tokens against this limit, so it is
# deliberately generous relative to the ~200-token JSON answer.
MAX_COMPLETION_TOKENS = 4096

_URGENCY_VALUES = ["emergency", "this_week", "flexible", "just_researching", "unknown"]

ANALYSIS_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "qualification_score": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
            "description": (
                "0.0-1.0: how likely this call is a genuine, actionable lead for "
                "the business — not a generic 'did the call go well' flag. "
                "0.0 = spam/wrong number/solicitor/explicitly not interested; "
                "~0.5 = real interest but missing contact info, service detail, "
                "or otherwise incomplete; 1.0 = a real caller with a clear "
                "service need, a reachable callback number, and ideally a "
                "booked appointment."
            ),
        },
        "summary": {
            "type": "string",
            "description": "2-4 plain-English sentences a human can skim to know what this call was about and what happened.",
        },
        "is_qualified_lead": {
            "type": "boolean",
            "description": (
                "True iff this is a genuine prospective customer with a real "
                "service need — false for spam, wrong numbers, solicitors, or "
                "a caller who said they weren't interested."
            ),
        },
        "caller_name": {
            "type": ["string", "null"],
            "description": "The caller's name if they gave one, else null.",
        },
        "callback_number": {
            "type": ["string", "null"],
            "description": "A callback phone number if one was given or confirmed, else null.",
        },
        "service_requested": {
            "type": ["string", "null"],
            "description": "The service the caller asked about, in their own words, else null.",
        },
        "urgency": {
            "type": "string",
            "enum": _URGENCY_VALUES,
            "description": (
                "The caller's urgency/timeline, matching the qualification "
                "flow's own enum (emergency/this_week/flexible/"
                "just_researching), or 'unknown' if it was never established."
            ),
        },
        "appointment_booked": {
            "type": "boolean",
            "description": "True iff the transcript shows a specific appointment slot was actually booked on this call (not just offered).",
        },
    },
    "required": [
        "qualification_score",
        "summary",
        "is_qualified_lead",
        "caller_name",
        "callback_number",
        "service_requested",
        "urgency",
        "appointment_booked",
    ],
    "additionalProperties": False,
}

ANALYSIS_SCHEMA_NAME = "record_call_analysis"

RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": ANALYSIS_SCHEMA_NAME,
        "description": (
            "Structured analysis of one finished inbound call for "
            "RingRoute's lead-qualification pipeline."
        ),
        "strict": True,
        "schema": ANALYSIS_JSON_SCHEMA,
    },
}

SYSTEM_PROMPT = (
    "You are RingRoute's post-call analyst for a service-business AI phone "
    "receptionist. You will be given the full transcript of one finished "
    "inbound call. Read it, then respond with your analysis "
    "as a single JSON object matching the required schema — no other "
    "text.\n\n"
    "Judge the caller's genuine interest the way an experienced human "
    "receptionist reviewing the call would: a caller who gives their name "
    "but then says they're not interested, or who was clearly a wrong "
    "number or a solicitor, is NOT a qualified lead even though the agent "
    "may have collected some details. Base every field only on what the "
    "transcript actually shows — never invent a name, number, service, or "
    "urgency that wasn't stated."
)


class CallAnalysisError(RuntimeError):
    """Raised when the model's response has no usable structured output (refusal, truncation, empty or unparseable content)."""


@dataclass
class CallAnalysis:
    qualification_score: float
    summary: str
    is_qualified_lead: bool
    caller_name: str | None
    callback_number: str | None
    service_requested: str | None
    urgency: str
    appointment_booked: bool

    @classmethod
    def from_tool_input(cls, data: dict) -> "CallAnalysis":
        score = float(data["qualification_score"])
        score = max(0.0, min(1.0, score))  # clamp — the schema asks for 0-1 but doesn't enforce it client-side
        urgency = data.get("urgency") or "unknown"
        if urgency not in _URGENCY_VALUES:
            urgency = "unknown"
        return cls(
            qualification_score=score,
            summary=str(data["summary"]).strip(),
            is_qualified_lead=bool(data["is_qualified_lead"]),
            caller_name=data.get("caller_name") or None,
            callback_number=data.get("callback_number") or None,
            service_requested=data.get("service_requested") or None,
            urgency=urgency,
            appointment_booked=bool(data.get("appointment_booked", False)),
        )

    @classmethod
    def empty_transcript(cls) -> "CallAnalysis":
        """Fallback when a call ended with no transcript to analyze — no LLM call made."""
        return cls(
            qualification_score=0.0,
            summary="Call ended with no transcript captured.",
            is_qualified_lead=False,
            caller_name=None,
            callback_number=None,
            service_requested=None,
            urgency="unknown",
            appointment_booked=False,
        )

    def render_summary_text(self) -> str:
        """Flatten this into the single ``calls.summary`` text column.

        ``calls`` has no columns for the individual structured fields, and
        RR-6 is scoped to not add any (see the module docstring) — this is
        the one place that decides how they're folded into the existing
        ``summary``/``qualification_score`` pair so nothing the LLM captured
        is silently dropped on the floor.
        """
        details = (
            f"Lead: {'qualified' if self.is_qualified_lead else 'not qualified'} | "
            f"Service: {self.service_requested or 'not stated'} | "
            f"Urgency: {self.urgency} | "
            f"Caller: {self.caller_name or 'not given'} | "
            f"Callback: {self.callback_number or 'not given'} | "
            f"Appointment booked: {'yes' if self.appointment_booked else 'no'}"
        )
        return f"{self.summary}\n{details}"


def build_messages(transcript: str) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"Call transcript:\n\n{transcript}"},
    ]


def _get_client():
    """Construct the real OpenAI client. Overridden in tests via ``client=``."""
    import openai

    return openai.OpenAI()  # resolves OPENAI_API_KEY from the environment


def analyze_transcript(transcript: str, *, client=None) -> CallAnalysis:
    """Run the structured-output analysis call for one transcript.

    ``client`` is the test seam: pass a fake object exposing
    ``.chat.completions.create(...)`` to verify prompt-building and result-parsing
    without a real OpenAI account. With no transcript, this short-circuits
    with no API call at all.
    """
    if not transcript or not transcript.strip():
        return CallAnalysis.empty_transcript()

    client = client or _get_client()
    response = client.chat.completions.create(
        model=OPENAI_MODEL,
        max_completion_tokens=MAX_COMPLETION_TOKENS,
        messages=build_messages(transcript),
        response_format=RESPONSE_FORMAT,
    )

    choices = getattr(response, "choices", None) or []
    if not choices:
        raise CallAnalysisError("OpenAI response contained no choices")
    choice = choices[0]
    message = choice.message
    finish_reason = getattr(choice, "finish_reason", None)

    refusal = getattr(message, "refusal", None)
    if refusal:
        raise CallAnalysisError(f"OpenAI refused the analysis request: {refusal!r}")
    if finish_reason == "length":
        raise CallAnalysisError("OpenAI response was truncated (finish_reason='length')")

    content = getattr(message, "content", None)
    if not content or not str(content).strip():
        raise CallAnalysisError(f"OpenAI returned no content; finish_reason={finish_reason!r}")
    try:
        # Strict mode guarantees schema-valid JSON, but it still arrives as
        # text over the wire — always parse it, never string-match it.
        tool_input = json.loads(content)
    except (TypeError, ValueError) as exc:
        raise CallAnalysisError(f"OpenAI content was not valid JSON: {exc}") from exc
    if not isinstance(tool_input, dict):
        raise CallAnalysisError("OpenAI content was not a JSON object")
    try:
        return CallAnalysis.from_tool_input(tool_input)
    except (KeyError, TypeError, ValueError) as exc:
        raise CallAnalysisError(f"OpenAI output missing/invalid fields: {exc!r}") from exc


def run_call_analysis(
    call_id: int,
    transcript: str,
    *,
    client=None,
    session_factory=None,
    hubspot_client=None,
    sms_client=None,
) -> None:
    """Background-task entry point: analyze one call, persist the result, and
    (RR-7/RR-8) chain the HubSpot sync and SMS follow-up onto the end of the
    same run, independently of each other.

    Opens its own DB session rather than reusing the webhook request's
    (which FastAPI tears down once the request-handling path operation
    returns, before background tasks run) — looks the ``Call`` row back up
    by id instead of being handed the ORM object from the request.

    Never raises: a failure here (LLM error, malformed response, DB error)
    is logged and swallowed so it can't crash the background-task runner —
    see the module docstring's "Sync vs. background" section for the
    resulting retry tradeoff. The HubSpot sync (``app.hubspot_sync``) and
    SMS follow-up (``app.sms_outbound``) are each called directly from here,
    after ``summary``/``qualification_score``/``is_qualified_lead`` are
    committed — in their own separate ``try/except`` blocks, so a failure in
    one (or HubSpot simply not being configured) can never prevent the
    other from running. See each module's docstring for why this is the
    trigger point and how its qualification gate and idempotency work. Both
    are imported locally (not at module level) to avoid a circular import:
    both import ``CallAnalysis`` from this module.

    RR-9 reliability-audit fix — ``db.rollback()`` after each of this
    function's own ``except`` blocks: ``sync_lead_to_hubspot`` and
    ``send_sms_for_call`` both run against this *same* shared ``db``
    session (opened once, above). If one of them hits an unexpected error
    partway through its own ``db.commit()`` (not the ``IntegrityError`` each
    already catches internally for its own idempotency check, but something
    else — a dropped connection, a constraint violation neither module
    anticipated), SQLAlchemy leaves that session's transaction in a failed
    state that raises ``PendingRollbackError`` on every subsequent use until
    something calls ``.rollback()`` on it. Without that call here, an
    unexpected HubSpot-sync failure wouldn't just skip HubSpot (the
    documented, intended behavior) — it would silently take the *SMS* send
    down with it too, on the very first thing ``send_sms_for_call`` does
    (``db.query(Lead)...``), which is exactly the "one failure silently
    takes down an unrelated one" bug this task's pipeline audit asked to
    rule out. The two integrations' own internal ``try/except`` blocks
    (``IntegrityError`` for their own action_log dedupe, ``HubSpotError``/
    ``TwilioError`` for the external call itself) are unaffected by this —
    this is only a last-resort recovery for the *session*, for an error
    neither of those already handles.
    """
    session_factory = session_factory or SessionLocal
    db = session_factory()
    try:
        call_row = db.query(Call).filter(Call.id == call_id).one_or_none()
        if call_row is None:
            logger.warning("run_call_analysis: no Call row for id=%s; skipping", call_id)
            return

        try:
            analysis = analyze_transcript(transcript, client=client)
        except Exception:
            logger.exception("Post-call LLM analysis failed for call_id=%s", call_id)
            return

        try:
            call_row.summary = analysis.render_summary_text()
            call_row.qualification_score = analysis.qualification_score
            call_row.is_qualified_lead = analysis.is_qualified_lead
            db.add(call_row)
            db.commit()
        except Exception:
            # Matches this function's own "never raises... DB error...
            # logged and swallowed" contract above, which previously wasn't
            # actually true for this specific commit (nothing caught it) —
            # part of the same RR-9 audit fix as the rollback calls below.
            # The HubSpot/SMS chain below still gets a shot: both gate on
            # the in-memory `analysis` object, not a re-read of call_row's
            # just-failed columns, so they're unaffected by this failing.
            logger.exception("Failed to persist analysis result for call_id=%s", call_id)
            db.rollback()

        from app.hubspot_sync import sync_lead_to_hubspot

        try:
            sync_lead_to_hubspot(db, call_row, analysis, client=hubspot_client)
        except Exception:
            # sync_lead_to_hubspot already catches HubSpotError internally;
            # this is a last-resort guard against anything else unexpected
            # (e.g. a DB error), consistent with this function's "never
            # raises" contract. The rollback is load-bearing, not cosmetic
            # — see this function's docstring's "RR-9 reliability-audit fix"
            # paragraph: without it, the shared session is left unusable and
            # silently takes the independent SMS attempt below down with it.
            logger.exception("HubSpot sync raised unexpectedly for call_id=%s", call_id)
            db.rollback()

        from app.sms_outbound import send_sms_for_call

        try:
            # Deliberately a separate try/except from the HubSpot one above,
            # not an else/finally hanging off it — this must run whether or
            # not HubSpot sync succeeded (see this function's docstring and
            # app.sms_outbound's module docstring for why they're
            # independent failure domains).
            send_sms_for_call(db, call_row, analysis, client=sms_client)
        except Exception:
            logger.exception("SMS follow-up raised unexpectedly for call_id=%s", call_id)
            db.rollback()
    finally:
        db.close()
