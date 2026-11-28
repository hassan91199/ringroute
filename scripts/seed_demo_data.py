"""Seed a handful of realistic-looking demo rows for the RR-10 dashboard.

This writes ``Call``/``Lead``/``Appointment``/``SmsMessage`` rows directly
into the DB via ``app.db``/``app.models`` — it does **not** go through the
live webhook/LLM/Twilio pipeline (no Retell signature, no OpenAI call, no
real SMS send). It exists purely so there's something realistic to look at
when verifying the dashboard renders correctly, and it's reused as-is for
RR-11's recorded demo.

Covers a mix, per the RR-10 brief:

1. A qualified call with a booked + confirmed appointment and an SMS thread.
2. A qualified call with no appointment booked yet (the booking-link case).
3. An unqualified call.
4. An escalated call.

Idempotent: every seeded ``Call`` carries a ``retell_call_id`` prefixed with
``demo-seed-``, and running this script deletes any rows already tagged that
way (and their dependent leads/appointments/sms_messages) before inserting
fresh ones — so repeated runs don't pile up duplicate rows. Safe to run
against an empty or already-seeded DB alike.

Usage::

    python -m scripts.seed_demo_data
"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.db import SessionLocal
from app.models import Appointment, Call, Lead, SmsMessage

_SEED_PREFIX = "demo-seed-"


def _clear_existing_seed_data(db) -> None:
    """Remove any previously-seeded rows (and their dependents) so reruns
    don't pile up duplicates. Matches on the ``demo-seed-`` retell_call_id
    prefix, which only this script ever writes."""
    seeded_call_ids = [
        call_id
        for (call_id,) in db.query(Call.id).filter(Call.retell_call_id.like(f"{_SEED_PREFIX}%")).all()
    ]
    if not seeded_call_ids:
        return

    seeded_lead_ids = [
        lead_id for (lead_id,) in db.query(Lead.id).filter(Lead.call_id.in_(seeded_call_ids)).all()
    ]

    if seeded_lead_ids:
        db.query(SmsMessage).filter(SmsMessage.lead_id.in_(seeded_lead_ids)).delete(synchronize_session=False)
    db.query(Appointment).filter(Appointment.call_id.in_(seeded_call_ids)).delete(synchronize_session=False)
    db.query(Lead).filter(Lead.call_id.in_(seeded_call_ids)).delete(synchronize_session=False)
    db.query(Call).filter(Call.id.in_(seeded_call_ids)).delete(synchronize_session=False)
    db.commit()


def _seed(db) -> None:
    now = datetime.utcnow()

    # --- 1. Qualified call, booked + confirmed appointment, SMS thread ----
    call_1 = Call(
        retell_call_id=f"{_SEED_PREFIX}qualified-booked",
        direction="inbound",
        status="ended",
        started_at=now - timedelta(days=2, hours=3),
        ended_at=now - timedelta(days=2, hours=3) + timedelta(minutes=6),
        transcript=(
            "Agent: Thank you for calling Summit Plumbing & Heating, this is the virtual receptionist, "
            "how can I help you today?\n"
            "Caller: Hi, yeah, I've got a water heater that's leaking pretty bad "
            "in the garage, I need someone out as soon as possible.\n"
            "Agent: Sorry to hear that. Can I get your name and a callback number?\n"
            "Caller: It's Daniel Ortiz, 555-201-4488.\n"
            "Agent: Got it, Daniel. And just to confirm, this is for a leaking "
            "water heater at your property, is that right?\n"
            "Caller: Yeah, it's been dripping since this morning, there's water "
            "pooling on the floor now.\n"
            "Agent: Understood, that sounds urgent. Let me check today's "
            "availability... I have a slot at 2:00 PM today. Does that work?\n"
            "Caller: Yes, that's perfect.\n"
            "Agent: Great, you're booked for 2:00 PM today. We'll send a "
            "confirmation text with the details. Anything else?\n"
            "Caller: No, that covers it. Thanks!\n"
            "Agent: Of course, Daniel, see you at 2."
        ),
        summary=(
            "Caller Daniel Ortiz reported an actively leaking water heater "
            "(emergency urgency). Name and callback number collected, booked "
            "same-day at 2:00 PM. Clear qualified lead: real service need, "
            "urgent, booking completed on the call."
        ),
        qualification_score=0.95,
        is_qualified_lead=True,
        escalated=False,
        escalation_reason=None,
    )

    # --- 2. Qualified call, no appointment yet (booking-link case) --------
    call_2 = Call(
        retell_call_id=f"{_SEED_PREFIX}qualified-no-booking",
        direction="inbound",
        status="ended",
        started_at=now - timedelta(days=1, hours=5),
        ended_at=now - timedelta(days=1, hours=5) + timedelta(minutes=4),
        transcript=(
            "Agent: Thank you for calling Summit Plumbing & Heating, this is the virtual receptionist, "
            "how can I help you today?\n"
            "Caller: Hey, I think I have a slow drain in my kitchen, it's been "
            "backing up for a few days. Not an emergency, just annoying.\n"
            "Agent: Got it, I can get that scheduled. Can I get your name and "
            "phone number?\n"
            "Caller: Priya Nair, 555-330-7761.\n"
            "Agent: Thanks, Priya. What's a good email too, in case we need to "
            "send details?\n"
            "Caller: priya.nair@example.com.\n"
            "Agent: Perfect. I don't have an opening on the call right now that "
            "lines up with what you need, but I'll text you a link to pick a "
            "time that works for you.\n"
            "Caller: Sounds good, thanks.\n"
            "Agent: You're welcome, talk soon."
        ),
        summary=(
            "Caller Priya Nair has a slow kitchen drain, non-urgent (\"flexible\" "
            "urgency). Name, phone, and email collected. No slot booked during "
            "the call; a booking-link text was queued for her to self-schedule. "
            "Qualified lead: real, specific service request with full contact "
            "info."
        ),
        qualification_score=0.6,
        is_qualified_lead=True,
        escalated=False,
        escalation_reason=None,
    )

    # --- 3. Unqualified call ------------------------------------------------
    call_3 = Call(
        retell_call_id=f"{_SEED_PREFIX}unqualified",
        direction="inbound",
        status="ended",
        started_at=now - timedelta(hours=14),
        ended_at=now - timedelta(hours=14) + timedelta(minutes=2),
        transcript=(
            "Agent: Thank you for calling Summit Plumbing & Heating, this is the virtual receptionist, "
            "how can I help you today?\n"
            "Caller: Hi, do you guys do, like, general handyman stuff? Like "
            "hanging shelves and patching drywall?\n"
            "Agent: We're a plumbing-focused shop, so we handle things like "
            "leaks, drains, water heaters, and fixture installs. Handyman work "
            "like shelving or drywall isn't something we take on.\n"
            "Caller: Oh okay, no worries, just wanted to check.\n"
            "Agent: No problem at all, have a good day.\n"
            "Caller: You too, bye."
        ),
        summary=(
            "Caller asked about general handyman work (shelving, drywall "
            "patching) — outside this business's plumbing-only service scope. "
            "No lead details collected, nothing booked. Not a qualified lead: "
            "no matching service need."
        ),
        qualification_score=0.05,
        is_qualified_lead=False,
        escalated=False,
        escalation_reason=None,
    )

    # --- 4. Escalated call ---------------------------------------------------
    call_4 = Call(
        retell_call_id=f"{_SEED_PREFIX}escalated",
        direction="inbound",
        status="ended",
        started_at=now - timedelta(hours=3),
        ended_at=now - timedelta(hours=3) + timedelta(minutes=5),
        transcript=(
            "Agent: Thank you for calling Summit Plumbing & Heating, this is the virtual receptionist, "
            "how can I help you today?\n"
            "Caller: This is the third time I've called about the same job you "
            "guys botched last month, I want to talk to the owner right now, "
            "not a bot.\n"
            "Agent: I'm really sorry for the frustration. I'm going to get a "
            "real person looped in on this right away rather than try to handle "
            "it myself.\n"
            "Caller: Fine. Just have someone call me back today.\n"
            "Agent: Understood, someone will be in touch today."
        ),
        summary=(
            "Caller was upset about a prior job and explicitly asked for a "
            "human/the owner, not the agent. Escalated immediately rather than "
            "continuing the scripted flow."
        ),
        qualification_score=None,
        is_qualified_lead=None,
        escalated=True,
        escalation_reason="Upset repeat caller explicitly requested to speak with a human/owner about a prior job.",
    )

    db.add_all([call_1, call_2, call_3, call_4])
    db.commit()
    for call in (call_1, call_2, call_3, call_4):
        db.refresh(call)

    # --- Leads ---------------------------------------------------------------
    lead_1 = Lead(
        call_id=call_1.id,
        name="Daniel Ortiz",
        phone="+15552014488",
        email=None,
        qualification_score=1.0,
        hubspot_contact_id="demo-hubspot-contact-1",
        crm_synced=True,
        crm_synced_at=call_1.ended_at,
    )
    lead_2 = Lead(
        call_id=call_2.id,
        name="Priya Nair",
        phone="+15553307761",
        email="priya.nair@example.com",
        qualification_score=0.5,
        hubspot_contact_id="demo-hubspot-contact-2",
        crm_synced=True,
        crm_synced_at=call_2.ended_at,
    )
    db.add_all([lead_1, lead_2])
    db.commit()
    db.refresh(lead_1)
    db.refresh(lead_2)

    # --- Appointment (call 1 only) --------------------------------------------
    # Fixed at 2:00 PM on the call's own date (naive-UTC storage convention,
    # same as calls.started_at/ended_at) so it matches the "2:00 PM today"
    # the transcript/SMS text below refer to, regardless of when this script
    # happens to run.
    appointment_1_start = call_1.started_at.replace(hour=14, minute=0, second=0, microsecond=0)
    appointment_1 = Appointment(
        call_id=call_1.id,
        lead_id=lead_1.id,
        start_time=appointment_1_start,
        end_time=appointment_1_start + timedelta(hours=1),
        status="confirmed",
    )
    db.add(appointment_1)
    db.commit()

    # --- SMS threads -----------------------------------------------------------
    sms_rows = [
        SmsMessage(
            direction="outbound",
            lead_id=lead_1.id,
            call_id=call_1.id,
            from_number="+15559876543",
            to_number=lead_1.phone,
            body=(
                f"Hi Daniel, this is Summit Plumbing & Heating confirming your "
                f"appointment today at {appointment_1_start.strftime('%-I:%M %p')}. "
                f"Reply YES to confirm."
            ),
            created_at=call_1.ended_at + timedelta(minutes=1),
            twilio_message_sid="demo-seed-sms-1-out",
        ),
        SmsMessage(
            direction="inbound",
            lead_id=lead_1.id,
            call_id=call_1.id,
            from_number=lead_1.phone,
            to_number="+15559876543",
            body="YES",
            created_at=call_1.ended_at + timedelta(minutes=8),
            twilio_message_sid="demo-seed-sms-1-in",
        ),
        SmsMessage(
            direction="outbound",
            lead_id=lead_2.id,
            call_id=call_2.id,
            from_number="+15559876543",
            to_number=lead_2.phone,
            body=(
                "Hi Priya, thanks for calling Summit Plumbing & Heating! Pick a "
                "time that works for you here: https://ringroute-demo.example.com/"
                f"book?lead_id={lead_2.id}"
            ),
            created_at=call_2.ended_at + timedelta(minutes=1),
            twilio_message_sid="demo-seed-sms-2-out",
        ),
    ]
    db.add_all(sms_rows)
    db.commit()


def main() -> None:
    db = SessionLocal()
    try:
        _clear_existing_seed_data(db)
        _seed(db)
        seeded = db.query(Call).filter(Call.retell_call_id.like(f"{_SEED_PREFIX}%")).count()
        print(f"Seeded {seeded} demo calls (retell_call_id prefix {_SEED_PREFIX!r}).")
    finally:
        db.close()


if __name__ == "__main__":
    main()
