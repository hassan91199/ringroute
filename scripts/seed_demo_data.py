"""Seed realistic-looking demo rows for the dashboard (RR-10, reused for RR-11).

This writes ``Call``/``Lead``/``Appointment``/``SmsMessage`` rows directly
into the DB via ``app.db``/``app.models``. It does **not** go through the
live webhook/LLM/Twilio pipeline (no Retell signature, no OpenAI call, no
real SMS send). It exists so the dashboard looks like a business that has
been taking calls for a couple of weeks, and so a live call placed during a
recording stands out at the top of the list.

Twelve calls over the last ~two weeks: mixed services (water heater, drains,
AC, furnace, burst pipe, installs), scores and outcomes (qualified and booked,
qualified needing follow-up, unqualified, an escalated emergency, an upset
repeat caller, a few completed jobs, two upcoming bookings).

All contact details are fictional: 555-01xx phone numbers and example.com
emails. No seeded lead shares a phone number or email with a real caller, so
the live pipeline (one lead per call; HubSpot matching by email or phone;
inbound SMS matched by phone) can't attach a live call to a seeded row.

The two upcoming bookings sit on the next business day at 1 PM and the one
after at 9 AM (business time, America/Los_Angeles), never at 10 AM, so the
scripted demo call's "Monday at 10" stays bookable.

Idempotent: every seeded ``Call`` carries a ``retell_call_id`` prefixed with
``demo-seed-``, and each run deletes rows already tagged that way (and their
dependents) before inserting fresh ones.

Usage::

    python -m scripts.seed_demo_data
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from app.db import SessionLocal
from app.models import Appointment, Call, Lead, SmsMessage
from app.scheduling import BUSINESS_TIMEZONE as BUSINESS_TZ

_SEED_PREFIX = "demo-seed-"
_BUSINESS = "Summit Plumbing & Heating"
_OUR_NUMBER = "+15035550100"
_GREETING = f"Agent: Thank you for calling {_BUSINESS}, this is the virtual receptionist, how can I help you today?\n"


def _utc(day: date, hour: int, minute: int = 0) -> datetime:
    """A business-local wall time on ``day`` as the naive UTC the DB stores."""
    local = datetime(day.year, day.month, day.day, hour, minute, tzinfo=BUSINESS_TZ)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def _next_business_days(today: date, count: int) -> list[date]:
    days, d = [], today
    while len(days) < count:
        d += timedelta(days=1)
        if d.weekday() < 5:
            days.append(d)
    return days


def _calls(today: date) -> list[dict]:
    """The seeded calls, oldest first. ``days_ago``/``at`` are business-local."""
    upcoming_1, upcoming_2 = _next_business_days(today, 2)
    return [
        {
            "key": "burst-pipe-emergency",
            "days_ago": 13, "at": (6, 52), "minutes": 4,
            "lead": ("Marcus Bell", "+15035550117", "marcus.bell@example.com"),
            "transcript": (
                "Caller: A pipe just burst in my basement, water is spraying everywhere!\n"
                "Agent: That's an emergency. First, can you shut off the main water valve? It's usually where the line enters the house.\n"
                "Caller: Okay... okay, it's off. It's still about two inches of water down here.\n"
                "Agent: Thank you. Can I get your name and is this the best number to reach you?\n"
                "Caller: Marcus Bell, yes, this number.\n"
                "Agent: Marcus, I'm connecting you to our on-call technician right now so they can get to you this morning."
            ),
            "summary": (
                "Burst pipe in the basement with active flooding; caller shut off the main valve on the "
                "agent's prompt. Emergency: escalated to the on-call technician, who attended the same morning."
            ),
            "score": 0.95, "qualified": True,
            "escalated": "Active burst pipe flooding the basement; transferred to the on-call technician.",
            "appointment": ((13, 9), "completed"),
        },
        {
            "key": "ac-not-cooling",
            "days_ago": 11, "at": (14, 18), "minutes": 3,
            "lead": ("Sofia Ramirez", "+15035550124", "sofia.ramirez@example.com"),
            "transcript": (
                "Caller: Our AC is running but it's blowing warm air. It's a Carrier unit, about eight years old.\n"
                "Agent: Sorry about that. Can I get your name, and is this number the best one for you?\n"
                "Caller: Sofia Ramirez, yes it is.\n"
                "Agent: Thanks, Sofia. I have tomorrow at 11 AM open, would that work?\n"
                "Caller: Tomorrow at 11 is great.\n"
                "Agent: You're booked for tomorrow at 11 AM. You'll get a text confirmation shortly."
            ),
            "summary": (
                "Central AC (Carrier, ~8 years) running but blowing warm air. Name and number collected, "
                "booked next day 11 AM. Qualified: clear service need and booked on the call."
            ),
            "score": 0.85, "qualified": True,
            "appointment": ((10, 11), "completed"),
        },
        {
            "key": "furnace-no-heat",
            "days_ago": 8, "at": (8, 5), "minutes": 4,
            "lead": ("Greg Whitfield", "+15035550131", "greg.whitfield@example.com"),
            "transcript": (
                "Caller: Our furnace won't come on this morning. The thermostat says heating but nothing's happening.\n"
                "Agent: That's no fun this time of year. Is anyone in the home vulnerable to the cold, like an infant or elderly person?\n"
                "Caller: No, just me and my wife. We've got space heaters for now.\n"
                "Agent: Okay. Can I get your name and an email for the confirmation?\n"
                "Caller: Greg Whitfield, greg.whitfield@example.com.\n"
                "Agent: Thanks, Greg. I can get a technician there today at 3 PM.\n"
                "Caller: Perfect, book it."
            ),
            "summary": (
                "Gas furnace not igniting; thermostat calling for heat. No vulnerable occupants, space heaters "
                "in use. Booked same day 3 PM. Qualified, urgent."
            ),
            "score": 0.9, "qualified": True,
            "appointment": ((8, 15), "completed"),
        },
        {
            "key": "tankless-install-quote",
            "days_ago": 6, "at": (10, 40), "minutes": 5,
            "lead": ("Aisha Khan", "+15035550138", "aisha.khan@example.com"),
            "transcript": (
                "Caller: Hi, we're thinking of replacing our old tank water heater with a tankless one. Do you do installs?\n"
                "Agent: We do. Is your current heater gas or electric?\n"
                "Caller: Gas, 50 gallons, about twelve years old.\n"
                "Agent: Got it. A technician would come out to look at venting and gas line sizing and give you a quote. "
                "Can I get your name and email?\n"
                "Caller: Aisha Khan, aisha.khan@example.com.\n"
                "Agent: The first opening that suits a site visit is next week. Shall I book it?\n"
                "Caller: Yes please."
            ),
            "summary": (
                "Wants to replace a 12-year-old 50-gallon gas tank heater with a tankless unit. Site visit "
                "booked for venting/gas-line assessment and quote. Qualified install lead."
            ),
            "score": 0.8, "qualified": True,
            "appointment": ((upcoming_2, 9), "booked"),
        },
        {
            "key": "running-toilet-follow-up",
            "days_ago": 5, "at": (16, 22), "minutes": 3,
            "lead": ("Tom Becker", "+15035550142", "tom.becker@example.com"),
            "transcript": (
                "Caller: My toilet keeps running, and the bathroom sink drips. I rent, so I'm not sure if I can book you directly.\n"
                "Agent: No problem. Would you like us to call you back once you've checked with your landlord?\n"
                "Caller: Yeah, that'd be good. Tom Becker, this number's fine.\n"
                "Agent: Got it, Tom. Someone from our team will follow up."
            ),
            "summary": (
                "Running toilet and dripping bathroom faucet in a rental. Caller needs landlord approval "
                "before booking. Needs follow-up: callback requested."
            ),
            "score": 0.5, "qualified": True,
            "sms": "Hi Tom, thanks for calling {biz}. A member of our team will call you shortly to find a time. Reply STOP to opt out.",
        },
        {
            "key": "unqualified",
            "days_ago": 4, "at": (11, 3), "minutes": 2,
            "transcript": (
                "Caller: Hi, do you guys do, like, general handyman stuff? Hanging shelves and patching drywall?\n"
                "Agent: We're a plumbing and heating company, so we handle leaks, drains, water heaters and HVAC. "
                "Shelving and drywall isn't something we take on.\n"
                "Caller: Oh okay, no worries.\n"
                "Agent: No problem at all, have a good day."
            ),
            "summary": (
                "Caller asked about general handyman work (shelving, drywall), outside the plumbing and "
                "heating service scope. No details collected. Not a qualified lead."
            ),
            "score": 0.05, "qualified": False,
        },
        {
            "key": "water-softener-install",
            "days_ago": 3, "at": (13, 47), "minutes": 4,
            "lead": ("Linda Park", "+15035550153", "linda.park@example.com"),
            "transcript": (
                "Caller: We just moved in and the water is really hard, there's scale on everything. Do you install water softeners?\n"
                "Agent: We do. Can I get your name and is this the best number?\n"
                "Caller: Linda Park, yes.\n"
                "Agent: Thanks, Linda. I can book a technician to test the water and quote an install. "
                "The earliest I have is early next week, at 1 PM.\n"
                "Caller: That works."
            ),
            "summary": (
                "New homeowner with hard-water scaling; wants a water softener installed. Booked a water "
                "test and install quote for early next week. Qualified install lead."
            ),
            "score": 0.75, "qualified": True,
            "appointment": ((upcoming_1, 13), "booked"),
        },
        {
            "key": "qualified-booked",
            "days_ago": 2, "at": (11, 15), "minutes": 6,
            "lead": ("Daniel Ortiz", "+15035550161", "daniel.ortiz@example.com"),
            "transcript": (
                "Caller: Hi, yeah, I've got a water heater that's leaking pretty bad in the garage, I need someone out as soon as possible.\n"
                "Agent: Sorry to hear that. Can I get your name and a callback number?\n"
                "Caller: It's Daniel Ortiz, this number is fine.\n"
                "Agent: Got it, Daniel. Let me check today's availability... I have a slot at 2:00 PM today. Does that work?\n"
                "Caller: Yes, that's perfect.\n"
                "Agent: Great, you're booked for 2:00 PM today. We'll send a confirmation text with the details."
            ),
            "summary": (
                "Actively leaking water heater in the garage. Name and callback number collected, booked "
                "same day at 2:00 PM. Qualified: urgent need, booked on the call."
            ),
            "score": 0.95, "qualified": True,
            "appointment": ((2, 14), "confirmed"),
            "sms_reply": "YES",
        },
        {
            "key": "spam-sales-call",
            "days_ago": 2, "at": (15, 31), "minutes": 1,
            "transcript": (
                "Caller: Hi, I'm calling about your business's Google listing, we can get you to the top of search results...\n"
                "Agent: Thanks, but this line is for customers needing plumbing or heating service. Have a good day."
            ),
            "summary": "Marketing/sales solicitation, not a customer. No service need. Not a qualified lead.",
            "score": 0.0, "qualified": False,
        },
        {
            "key": "qualified-no-booking",
            "days_ago": 1, "at": (9, 20), "minutes": 4,
            "lead": ("Priya Nair", "+15035550175", "priya.nair@example.com"),
            "transcript": (
                "Caller: I think I have a slow drain in my kitchen, it's been backing up for a few days. Not an emergency.\n"
                "Agent: Got it. Can I get your name and an email in case we need to send details?\n"
                "Caller: Priya Nair, priya.nair@example.com.\n"
                "Agent: Thanks, Priya. I don't have a time on the call that suits you, so someone from the team will reach out to schedule."
            ),
            "summary": (
                "Slow kitchen drain backing up for several days, non-urgent. Name, phone and email collected; "
                "no slot suited the caller, so a scheduling callback was queued. Qualified."
            ),
            "score": 0.6, "qualified": True,
            "sms": "Hi Priya, thanks for calling {biz}. A member of our team will call you shortly to find a time. Reply STOP to opt out.",
        },
        {
            "key": "sewer-smell",
            "days_ago": 1, "at": (14, 2), "minutes": 5,
            "lead": ("Kevin Oneill", "+15035550186", "kevin.oneill@example.com"),
            "transcript": (
                "Caller: There's a sewer smell in our basement and the floor drain gurgles when the washer runs.\n"
                "Agent: That can point to a venting issue or a partial blockage in the main line. Has there been any backup?\n"
                "Caller: Not yet, just the smell.\n"
                "Agent: Okay. Can I get your name, and is this number best?\n"
                "Caller: Kevin Oneill, yes.\n"
                "Agent: Thanks, Kevin. We'd recommend a camera inspection of the line. Someone from the team will call to set it up."
            ),
            "summary": (
                "Sewer odour in the basement; floor drain gurgles when the washer drains. No backup yet. "
                "Camera inspection recommended, callback to schedule. Qualified."
            ),
            "score": 0.7, "qualified": True,
            "sms": "Hi Kevin, thanks for calling {biz}. A member of our team will call you shortly to find a time. Reply STOP to opt out.",
        },
        {
            "key": "escalated",
            "days_ago": 0, "at": (10, 5), "minutes": 5,
            "transcript": (
                "Caller: This is the third time I've called about the same job you guys botched last month, "
                "I want to talk to the owner right now, not a bot.\n"
                "Agent: I'm really sorry for the frustration. I'm going to get a real person looped in on this right away.\n"
                "Caller: Fine. Just have someone call me back today.\n"
                "Agent: Understood, someone will be in touch today."
            ),
            "summary": (
                "Upset repeat caller about a prior job; explicitly asked for a human/the owner. Escalated "
                "immediately rather than continuing the scripted flow."
            ),
            "score": None, "qualified": None,
            "escalated": "Upset repeat caller explicitly requested to speak with a human/owner about a prior job.",
        },
    ]


def _clear_existing_seed_data(db) -> None:
    """Remove previously seeded rows (and their dependents), matched on the
    ``demo-seed-`` retell_call_id prefix that only this script writes."""
    seeded_call_ids = [
        call_id
        for (call_id,) in db.query(Call.id).filter(Call.retell_call_id.like(f"{_SEED_PREFIX}%")).all()
    ]
    if not seeded_call_ids:
        return
    db.query(SmsMessage).filter(SmsMessage.call_id.in_(seeded_call_ids)).delete(synchronize_session=False)
    db.query(Appointment).filter(Appointment.call_id.in_(seeded_call_ids)).delete(synchronize_session=False)
    db.query(Lead).filter(Lead.call_id.in_(seeded_call_ids)).delete(synchronize_session=False)
    db.query(Call).filter(Call.id.in_(seeded_call_ids)).delete(synchronize_session=False)
    db.commit()


def _seed(db) -> None:
    today = datetime.now(BUSINESS_TZ).date()
    sid = 0

    for spec in _calls(today):
        call_day = today - timedelta(days=spec["days_ago"])
        started = _utc(call_day, *spec["at"])
        ended = started + timedelta(minutes=spec["minutes"])
        escalation = spec.get("escalated")
        call = Call(
            retell_call_id=f"{_SEED_PREFIX}{spec['key']}",
            direction="inbound",
            status="ended",
            started_at=started,
            ended_at=ended,
            transcript=_GREETING + spec["transcript"],
            summary=spec["summary"],
            qualification_score=spec["score"],
            is_qualified_lead=spec["qualified"],
            escalated=bool(escalation),
            escalation_reason=escalation,
        )
        db.add(call)
        db.flush()

        if "lead" not in spec:
            continue
        name, phone, email = spec["lead"]
        lead = Lead(
            call_id=call.id,
            name=name,
            phone=phone,
            email=email,
            qualification_score=spec["score"],
            # Real HubSpot ids are filled in by scripts/seed_hubspot_demo.py.
            hubspot_contact_id=None,
            crm_synced=False,
        )
        db.add(lead)
        db.flush()

        first_name = name.split(" ")[0]
        sms_bodies: list[tuple[str, str, int]] = []  # (direction, body, minutes after call end)

        if "appointment" in spec:
            (when, hour), status = spec["appointment"]
            appt_day = when if isinstance(when, date) else today - timedelta(days=when)
            start = _utc(appt_day, hour)
            db.add(Appointment(
                call_id=call.id, lead_id=lead.id,
                start_time=start, end_time=start + timedelta(hours=1), status=status,
            ))
            local = start.replace(tzinfo=timezone.utc).astimezone(BUSINESS_TZ)
            sms_bodies.append((
                "outbound",
                f"Hi {first_name}, this confirms your appointment with {_BUSINESS} for "
                f"{local.strftime('%A, %B %-d at %-I:%M %p %Z')}. Need to change it? Just give us a call. "
                f"Reply STOP to opt out.",
                1,
            ))
        elif "sms" in spec:
            sms_bodies.append(("outbound", spec["sms"].replace("{biz}", _BUSINESS), 1))
        if "sms_reply" in spec:
            sms_bodies.append(("inbound", spec["sms_reply"], 7))

        for direction, body, after in sms_bodies:
            sid += 1
            outbound = direction == "outbound"
            db.add(SmsMessage(
                direction=direction,
                lead_id=lead.id,
                call_id=call.id,
                from_number=_OUR_NUMBER if outbound else phone,
                to_number=phone if outbound else _OUR_NUMBER,
                body=body,
                created_at=ended + timedelta(minutes=after),
                twilio_message_sid=f"{_SEED_PREFIX}sms-{sid}",
            ))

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
