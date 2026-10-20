"""Read-only dashboard API (RR-10).

The Next.js dashboard (``dashboard/``) lists calls and shows each call's
transcript, qualification score, and status — but, per the RR-10 brief, it
reads that data through a read API rather than talking to Postgres
directly. This module is that API: two ``GET`` endpoints, no writes.

- ``GET /api/calls`` — a table-view listing of calls, newest first.
- ``GET /api/calls/{id}`` — one call's full detail: everything from the
  listing plus the transcript, the associated ``Lead``, the ``Appointment``
  if one was booked, and the lead's ``sms_messages`` history.

Demo-scale data only: the listing endpoint caps at 100 rows via a plain
``LIMIT``/offset, not real pagination infrastructure (cursor tokens, total
counts, etc.) — this is a portfolio-demo dashboard, not a product.

**Known limitation, by design, not oversight:** there is no authentication
or authorization on these endpoints. That mirrors this repo's documented
"no live deploy, local-only demo" posture (see README's Deployment policy)
— this is fine for a recorded local walkthrough over docker-compose, and
would not be fine to expose publicly as-is. If this ever needed to run
somewhere actually reachable, these endpoints would need auth in front of
them first.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Appointment, Call, Lead, SmsMessage

router = APIRouter(prefix="/api/calls", tags=["dashboard"])

# Demo-scale cap for the listing endpoint — see module docstring.
_LIST_LIMIT = 100


class CallSummaryOut(BaseModel):
    """Enough fields for a table-view row — RR-10 brief's exact list."""

    id: int
    direction: str
    status: str
    qualification_score: float | None
    is_qualified_lead: bool | None
    escalated: bool
    started_at: datetime
    ended_at: datetime | None

    model_config = {"from_attributes": True}


class LeadOut(BaseModel):
    id: int
    name: str | None
    phone: str | None
    email: str | None

    model_config = {"from_attributes": True}


class AppointmentOut(BaseModel):
    id: int
    start_time: datetime
    end_time: datetime
    status: str

    model_config = {"from_attributes": True}


class SmsMessageOut(BaseModel):
    direction: str
    body: str
    created_at: datetime

    model_config = {"from_attributes": True}


class CallDetailOut(CallSummaryOut):
    transcript: str | None
    summary: str | None
    escalation_reason: str | None
    lead: LeadOut | None
    appointment: AppointmentOut | None
    sms_messages: list[SmsMessageOut]


@router.get("", response_model=list[CallSummaryOut])
def list_calls(db: Session = Depends(get_db)) -> list[Call]:
    """List calls, newest first, capped at ``_LIST_LIMIT`` rows.

    Demo-scale data — a simple ``LIMIT``, not real pagination (see module
    docstring).
    """
    return db.query(Call).order_by(Call.started_at.desc()).limit(_LIST_LIMIT).all()


@router.get("/{call_id}", response_model=CallDetailOut)
def get_call(call_id: int, db: Session = Depends(get_db)) -> CallDetailOut:
    """Full detail for one call: transcript, summary, escalation info, the
    associated ``Lead``, the ``Appointment`` if one was booked, and the
    lead's ``sms_messages`` history (chronological, oldest first).
    """
    call_row = db.query(Call).filter(Call.id == call_id).one_or_none()
    if call_row is None:
        raise HTTPException(status_code=404, detail="call not found")

    lead = db.query(Lead).filter(Lead.call_id == call_row.id).one_or_none()
    appointment = db.query(Appointment).filter(Appointment.call_id == call_row.id).one_or_none()

    sms_messages: list[SmsMessage] = []
    if lead is not None:
        sms_messages = (
            db.query(SmsMessage)
            .filter(SmsMessage.lead_id == lead.id)
            .order_by(SmsMessage.created_at.asc())
            .all()
        )

    return CallDetailOut(
        id=call_row.id,
        direction=call_row.direction,
        status=call_row.status,
        qualification_score=call_row.qualification_score,
        is_qualified_lead=call_row.is_qualified_lead,
        escalated=call_row.escalated,
        started_at=call_row.started_at,
        ended_at=call_row.ended_at,
        transcript=call_row.transcript,
        summary=call_row.summary,
        escalation_reason=call_row.escalation_reason,
        lead=LeadOut.model_validate(lead) if lead is not None else None,
        appointment=AppointmentOut.model_validate(appointment) if appointment is not None else None,
        sms_messages=[SmsMessageOut.model_validate(m) for m in sms_messages],
    )
