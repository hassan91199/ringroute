"""Mid-call tool-calling endpoints Retell's agent invokes synchronously,
while the caller is still on the line: check-availability, upsert-lead,
book-slot (RR-5), and escalate (RR-9).

These are wired into ``retell/conversation_flow.json`` as ``function`` nodes
pointing at a root-level ``tools`` entry per node, each with
``tool_type: "shared"``. See ``retell/agent_config.md`` for the full
request/response contract write-up and the exact docs this was confirmed
against; the short version:

    POST <this endpoint's url>
    X-Retell-Signature: v=<unix_ms>,d=<hex hmac-sha256>
    Content-Type: application/json

    {"name": "<tool name>", "call": {"call_id": "...", ...}, "args": {...}}

A 2xx JSON response is fed back into the conversation; each tool's
``response_variables`` (defined in ``conversation_flow.json``) pulls
specific fields out of it into dynamic variables the flow's prompts and
transition conditions can reference.

Auth: despite this being a *different* request (mid-call tool call, not the
post-call lifecycle webhook `/webhook/retell` from RR-4), Retell's
custom-function docs name the same header (``X-Retell-Signature``) and the
same SDK ``verify()`` entrypoint used for the general webhook scheme in
``app/retell_webhook.py`` — so this reuses that same ``verify_signature()``
rather than inventing a second auth scheme or skipping verification. See
``retell/agent_config.md`` ("Docs consulted") for the exact pages and quotes
this was confirmed from.

## RR-9: ``/tools/escalate``, the human-handoff tool

A fourth tool, following the exact same wiring (shared ``CustomTool``,
``X-Retell-Signature`` verification, same request/response contract) — but
reachable as a Retell **global node** (``global_node_setting`` on the
function node in ``conversation_flow.json``, confirmed live against
<https://docs.retellai.com/api-references/create-conversation-flow> and
<https://docs.retellai.com/build/conversation-flow/global-node> — see
``retell/agent_config.md`` for the exact fields quoted), so the agent can
jump to it from *any* node in the scripted flow, not just one wired-in edge,
whenever it genuinely can't help: something outside the qualification/
booking flow's scope, an upset caller, an explicit request for a human, or
an ambiguous request the scripted flow has no node for.

Unlike the other three tools (pure data lookups/writes with no side effect
outside this app), this one has a real-world side effect — a heads-up SMS to
the business owner — and it needs to fire *during or right after the call*,
not only once the later post-call analysis background task runs (which is
the whole point of a "live" escalation path, not just a report). So it's
synchronous, inline in the request, reusing ``app.twilio_client.TwilioClient``
(the same client RR-8's outbound follow-up SMS already uses) rather than
building a second SMS path. See ``escalate()`` below for the idempotency
gate (one owner alert per call, even if the agent calls this tool more than
once mid-call) and ``retell/agent_config.md`` for the node wiring.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import scheduling
from app.calls import get_or_create_call
from app.db import get_db
from app.models import ActionLog, Appointment, Call, Lead
from app.retell_webhook import SIGNATURE_HEADER, verify_signature
from app.twilio_client import TwilioClient, TwilioError

logger = logging.getLogger("ringroute")

router = APIRouter(prefix="/tools", tags=["retell-tools"])

# A rough, demo-appropriate mapping from the RR-4 flow's `urgency` enum onto
# Lead.qualification_score (an existing Float column — no schema change
# needed to carry this "qualification info"). Not a precise scoring model.
_URGENCY_SCORES = {
    "emergency": 1.0,
    "this_week": 0.75,
    "flexible": 0.5,
    "just_researching": 0.25,
}


def _api_key() -> str | None:
    # Read lazily (not at import time) so tests can monkeypatch the env var.
    return os.environ.get("RETELL_API_KEY")


async def _verify_and_parse(request: Request) -> tuple[str | None, dict]:
    """Verify ``X-Retell-Signature`` and pull ``(call_id, args)`` out of a
    Retell custom-function tool-call request. See ``_verify_and_parse_call``."""
    call_obj, args = await _verify_and_parse_call(request)
    return call_obj.get("call_id"), args


async def _verify_and_parse_call(request: Request) -> tuple[dict, dict]:
    """Verify ``X-Retell-Signature`` and pull ``(call_obj, args)`` out of a
    Retell custom-function tool-call request.

    Raises ``HTTPException`` (401/400) on a bad signature or malformed body,
    which FastAPI turns into a non-2xx response — Retell will surface that
    to the agent as a tool failure, per its documented contract.
    """
    raw_body = await request.body()
    signature = request.headers.get(SIGNATURE_HEADER)
    api_key = _api_key()

    if not api_key or not verify_signature(raw_body, signature, api_key):
        raise HTTPException(status_code=401, detail="invalid or missing signature")

    try:
        payload = json.loads(raw_body) if raw_body else {}
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="invalid JSON body")

    call_obj = payload.get("call") or {}
    args = payload.get("args") or {}
    return call_obj, args


@router.post("/check-availability")
async def check_availability(request: Request, db: Session = Depends(get_db)) -> dict:
    """Return open business-hour slots for a day, optionally flagging whether
    one specific requested slot is free.

    Args (under the tool-call envelope's ``args``):
    - ``date`` (``"YYYY-MM-DD"``, optional if ``start_time`` given)
    - ``start_time`` (ISO-8601, optional) — a specific slot to check

    "Free" is computed purely as business-hours slots for that day
    (``app/scheduling.py``) minus rows already in ``appointments`` for that
    day — no external calendar.
    """
    _call_id, args = await _verify_and_parse(request)

    date_str = args.get("date")
    start_time_str = args.get("start_time")

    requested_start_local = None
    if start_time_str:
        requested_start_local = scheduling.parse_local_datetime(start_time_str)
        target_date = requested_start_local.date()
    elif date_str:
        target_date = date.fromisoformat(date_str)
    else:
        raise HTTPException(status_code=422, detail="must provide 'date' or 'start_time'")

    slots_local = scheduling.day_slots_local(target_date)
    if not slots_local:
        return {
            "timezone": str(scheduling.BUSINESS_TIMEZONE),
            "business_hours": scheduling.BUSINESS_HOURS_DESCRIPTION,
            "date": target_date.isoformat(),
            "slots": [],
            "requested_slot_available": False if requested_start_local else None,
            "message": f"Closed that day ({scheduling.BUSINESS_HOURS_DESCRIPTION}).",
        }

    day_start_utc = scheduling.to_utc_naive(slots_local[0][0])
    day_end_utc = scheduling.to_utc_naive(slots_local[-1][1])
    booked_starts_utc = {
        row[0]
        for row in db.query(Appointment.start_time)
        .filter(Appointment.status == "booked")
        .filter(Appointment.start_time >= day_start_utc, Appointment.start_time < day_end_utc)
        .all()
    }

    slot_payload = []
    requested_available = None
    for start_local, end_local in slots_local:
        start_utc = scheduling.to_utc_naive(start_local)
        available = start_utc not in booked_starts_utc
        slot_payload.append(
            {
                "start_time": start_local.isoformat(),
                "end_time": end_local.isoformat(),
                "available": available,
            }
        )
        if requested_start_local is not None and start_local == requested_start_local:
            requested_available = available

    response = {
        "timezone": str(scheduling.BUSINESS_TIMEZONE),
        "business_hours": scheduling.BUSINESS_HOURS_DESCRIPTION,
        "date": target_date.isoformat(),
        "slots": slot_payload,
    }
    if requested_start_local is not None:
        response["requested_slot_available"] = bool(requested_available)
        if requested_available is None:
            response["message"] = "That requested time isn't a valid business-hours slot."
    return response


def _usable_phone(value) -> str | None:
    """Return ``value`` if it looks like an actual phone number, else None.

    The agent sometimes passes the caller's words ("the one I'm calling you
    from") instead of digits; those must not be stored as ``Lead.phone``.
    """
    if not isinstance(value, str):
        return None
    value = value.strip()
    if sum(ch.isdigit() for ch in value) < 7:
        return None
    if re.fullmatch(r"\+?[\d\s().-]+", value) is None:
        return None
    return value


@router.post("/upsert-lead")
async def upsert_lead(request: Request, db: Session = Depends(get_db)) -> dict:
    """Create or update the ``Lead`` row tied to the in-progress call.

    One lead per call (looked up by the ``calls`` row behind the tool-call
    envelope's ``call.call_id``), upserted by only overwriting fields that
    were actually provided. Local DB only — no HubSpot/CRM sync here
    (that's RR-7).
    """
    call_obj, args = await _verify_and_parse_call(request)
    call_id = call_obj.get("call_id")
    if not call_id:
        raise HTTPException(status_code=422, detail="missing call.call_id in tool-call request")

    call_row = get_or_create_call(db, retell_call_id=call_id)

    lead = db.query(Lead).filter(Lead.call_id == call_row.id).one_or_none()
    created = lead is None
    if lead is None:
        lead = Lead(call_id=call_row.id)

    if args.get("name") is not None:
        lead.name = args["name"]
    phone = _usable_phone(args.get("phone"))
    if phone is None and not _usable_phone(lead.phone):
        # The caller said "use the number I'm calling from" (or gave no
        # digits at all): fall back to the caller ID Retell reports for an
        # inbound phone call, so the follow-up SMS has somewhere to go.
        phone = _usable_phone(call_obj.get("from_number"))
    if phone is not None:
        lead.phone = phone
    if args.get("email") is not None:
        lead.email = args["email"]
    if args.get("urgency") is not None:
        lead.qualification_score = _URGENCY_SCORES.get(args["urgency"], lead.qualification_score)

    db.add(lead)
    db.commit()
    db.refresh(lead)

    return {
        "lead_id": lead.id,
        "name": lead.name,
        "phone": lead.phone,
        "email": lead.email,
        "qualification_score": lead.qualification_score,
        "created": created,
    }


@router.post("/book-slot")
async def book_slot(request: Request, db: Session = Depends(get_db)) -> dict:
    """Book a business-hours slot for the lead tied to this call.

    Re-validates availability server-side (never trusts that the agent
    already called ``check-availability``): rejects slots outside business
    hours/not on a slot boundary, rejects an already-booked slot found by a
    pre-insert query, and — because that query can still race with a
    concurrent booking for the same slot — falls back to catching the
    ``uq_appointments_start_time`` ``IntegrityError`` as the final, authoritative
    conflict guard.
    """
    call_id, args = await _verify_and_parse(request)
    if not call_id:
        raise HTTPException(status_code=422, detail="missing call.call_id in tool-call request")

    start_time_str = args.get("start_time")
    if not start_time_str:
        raise HTTPException(status_code=422, detail="missing 'start_time'")

    call_row = db.query(Call).filter(Call.retell_call_id == call_id).one_or_none()
    lead = db.query(Lead).filter(Lead.call_id == call_row.id).one_or_none() if call_row else None
    if lead is None:
        return {
            "booked": False,
            "reason": "no_lead",
            "message": "No lead on file for this call yet — collect the caller's name and number first.",
        }

    start_local = scheduling.parse_local_datetime(start_time_str)
    if not scheduling.is_aligned_slot(start_local):
        return {
            "booked": False,
            "reason": "invalid_slot",
            "message": f"That's not a valid business-hours slot ({scheduling.BUSINESS_HOURS_DESCRIPTION}).",
        }

    end_local = start_local + timedelta(minutes=scheduling.SLOT_MINUTES)
    start_utc = scheduling.to_utc_naive(start_local)
    end_utc = scheduling.to_utc_naive(end_local)

    # Fast, friendly pre-check — NOT the actual guard against a double-book,
    # just avoids an unnecessary IntegrityError round-trip in the common case.
    already_booked = (
        db.query(Appointment)
        .filter(Appointment.start_time == start_utc, Appointment.status == "booked")
        .one_or_none()
    )
    if already_booked is not None:
        return {
            "booked": False,
            "reason": "slot_taken",
            "message": "That time was just booked by someone else — please pick another slot.",
        }

    appointment = Appointment(
        call_id=call_row.id,
        lead_id=lead.id,
        start_time=start_utc,
        end_time=end_utc,
        status="booked",
    )
    db.add(appointment)
    try:
        db.commit()
    except IntegrityError:
        # The actual guard: two near-simultaneous requests both passed the
        # pre-check above and raced to insert — the unique constraint on
        # start_time let exactly one of them win.
        db.rollback()
        return {
            "booked": False,
            "reason": "slot_taken",
            "message": "That time was just booked by someone else — please pick another slot.",
        }
    db.refresh(appointment)

    return {
        "booked": True,
        "appointment_id": appointment.id,
        "start_time": start_local.isoformat(),
        "end_time": end_local.isoformat(),
    }


def _get_twilio_client() -> TwilioClient | None:
    """Construct the real Twilio client from env vars, or ``None`` if not
    configured. Mirrors ``app.sms_outbound``'s own helper of the same name —
    not imported from there to avoid coupling this module to that one's
    import-time side effects, and small enough not to be worth sharing.
    Read lazily (not at import time) so tests can monkeypatch the env vars
    or this function itself.
    """
    account_sid = os.environ.get("TWILIO_ACCOUNT_SID")
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN")
    if not account_sid or not auth_token:
        return None
    return TwilioClient(account_sid, auth_token)


def _owner_alert_body(call_row: Call, lead: Lead | None, reason: str) -> str:
    """Compose the owner heads-up SMS body: caller info if a Lead already
    exists for this call, plus the agent's escalation reason."""
    if lead is not None and (lead.name or lead.phone):
        caller_line = f"Caller: {lead.name or 'name not given'} ({lead.phone or 'no callback number on file'})."
    else:
        caller_line = "Caller: no lead details on file yet for this call."
    return (
        f"RingRoute: a call was escalated to a human. {caller_line} "
        f"Reason: {reason}"
    )


@router.post("/escalate")
async def escalate(request: Request, db: Session = Depends(get_db)) -> dict:
    """Escalate the in-progress call to a human (RR-9 — requirement #4 of the
    original brief: "the agent escalates to a human whenever it's unsure").

    Called by the agent (via the ``escalate_to_human`` global-node tool, see
    ``retell/conversation_flow.json``) when it genuinely can't help:
    something outside the qualification/booking flow's scope, an upset
    caller, an explicit request for a human, or an ambiguous request the
    scripted flow has no node for.

    Args (under the tool-call envelope's ``args``):
    - ``reason`` (string) — the agent's own brief explanation of why it's
      escalating. Not required at the schema level (a missing/empty reason
      still records the escalation rather than failing the whole tool call
      over a missing explanation — the escalation itself is the important
      signal), but defaults to a placeholder string if omitted.

    Two things happen, in this order:

    1. ``calls.escalated``/``calls.escalation_reason`` are written against
       the in-progress ``Call`` row — always, even on a repeated call for
       the same ``call_id`` (the agent invoking this tool more than once in
       one call just updates the reason to the latest one; it's a cheap,
       idempotent upsert either way, same as ``/tools/upsert-lead``).
    2. A heads-up SMS to ``OWNER_PHONE_NUMBER`` is sent *synchronously*,
       right here in the tool-call request — not deferred to the later
       ``run_call_analysis`` background task the way the RR-7/RR-8
       HubSpot/SMS follow-up chain is. That deferred path only runs once
       ``call_ended`` lands with a transcript, which could be minutes after
       this moment; the entire point of a live escalation path is that the
       business owner finds out during or immediately after the call, not
       only via a later report. Reuses ``app.twilio_client.TwilioClient``,
       the same client RR-8's outbound follow-up SMS already uses, rather
       than building a second SMS path.

    Idempotent the same way every other tool/webhook endpoint in this repo
    is: an ``action_log`` row keyed ``f"escalation_sms:{call_id}"`` gates the
    SMS send specifically, so a call that invokes this tool twice (or a
    retried tool-call delivery) still only sends the owner one alert — even
    though the DB field write above happens on every call.

    Never swallows an unexpected error into a false "success": a DB failure
    here raises normally (FastAPI turns an unhandled exception into a 500,
    which Retell's docs describe as a tool failure handed back to the
    agent — the correct behavior, not a silent no-op). A *Twilio* send
    failure, however, is caught and logged rather than raised — the
    escalation was still correctly recorded against the call either way, and
    a broken/misconfigured Twilio account shouldn't make the tool call look
    like it failed to the agent (which could make it retry or confuse the
    caller) when the actually-important state (the DB write) already
    succeeded.
    """
    call_id, args = await _verify_and_parse(request)
    if not call_id:
        raise HTTPException(status_code=422, detail="missing call.call_id in tool-call request")

    reason = (args.get("reason") or "").strip() or "No reason given by the agent."

    call_row = get_or_create_call(db, retell_call_id=call_id)
    call_row.escalated = True
    call_row.escalation_reason = reason
    db.add(call_row)
    db.commit()

    # Idempotency gate for the SMS specifically (see docstring): inserted
    # only now, after the field write above, which is cheap/safe to repeat.
    external_event_id = f"escalation_sms:{call_row.id}"
    action_log = ActionLog(event_type="escalation_sms", external_event_id=external_event_id, call_id=call_row.id)
    db.add(action_log)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.info("Owner already notified for call_id=%s; not sending a second alert", call_row.id)
        return {"escalated": True, "owner_notified": False, "message": "A team member will personally follow up."}

    owner_phone = os.environ.get("OWNER_PHONE_NUMBER")
    from_number = os.environ.get("TWILIO_FROM_NUMBER")
    twilio = _get_twilio_client()
    if not owner_phone or not from_number or twilio is None:
        logger.error(
            "OWNER_PHONE_NUMBER/TWILIO_FROM_NUMBER/Twilio credentials not fully configured; "
            "cannot send owner escalation alert for call_id=%s",
            call_row.id,
        )
        return {"escalated": True, "owner_notified": False, "message": "A team member will personally follow up."}

    lead = db.query(Lead).filter(Lead.call_id == call_row.id).one_or_none()
    body = _owner_alert_body(call_row, lead, reason)

    try:
        twilio.send_sms(to=owner_phone, from_=from_number, body=body)
    except TwilioError:
        logger.exception("Owner escalation alert SMS failed for call_id=%s", call_row.id)
        return {"escalated": True, "owner_notified": False, "message": "A team member will personally follow up."}

    return {"escalated": True, "owner_notified": True, "message": "A team member will personally follow up."}
