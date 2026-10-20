"""Mid-call tool-calling endpoints Retell's agent invokes synchronously,
while the caller is still on the line (RR-5): check-availability,
upsert-lead, book-slot.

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
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import scheduling
from app.calls import get_or_create_call
from app.db import get_db
from app.models import Appointment, Call, Lead
from app.retell_webhook import SIGNATURE_HEADER, verify_signature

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
    return call_obj.get("call_id"), args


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


@router.post("/upsert-lead")
async def upsert_lead(request: Request, db: Session = Depends(get_db)) -> dict:
    """Create or update the ``Lead`` row tied to the in-progress call.

    One lead per call (looked up by the ``calls`` row behind the tool-call
    envelope's ``call.call_id``), upserted by only overwriting fields that
    were actually provided. Local DB only — no HubSpot/CRM sync here
    (that's RR-7).
    """
    call_id, args = await _verify_and_parse(request)
    if not call_id:
        raise HTTPException(status_code=422, detail="missing call.call_id in tool-call request")

    call_row = get_or_create_call(db, retell_call_id=call_id)

    lead = db.query(Lead).filter(Lead.call_id == call_row.id).one_or_none()
    created = lead is None
    if lead is None:
        lead = Lead(call_id=call_row.id)

    if args.get("name") is not None:
        lead.name = args["name"]
    if args.get("phone") is not None:
        lead.phone = args["phone"]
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
