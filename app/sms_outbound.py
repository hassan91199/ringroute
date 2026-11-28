"""Outbound SMS follow-up after a qualified call (RR-8).

## Trigger point: chained onto the end of ``run_call_analysis``, independently of HubSpot sync

Called directly from ``app.post_call_analysis.run_call_analysis``, right
after it calls (RR-7's) ``sync_lead_to_hubspot`` — but in its own
``try/except``, not nested inside or dependent on that call succeeding.
These are two separate integrations with two separate failure domains (a
HubSpot outage/misconfigured token has nothing to do with whether Twilio can
send a text), and the existing precedent for "chain an independent
side-effect off the same analysis run" is exactly how ``sync_lead_to_hubspot``
itself is already chained off the LLM analysis — this just adds a second,
equally-independent chain link rather than growing a dependency between the
two integrations. See ``run_call_analysis``'s docstring for how the two
chains are ordered and isolated.

## Qualification gate + phone requirement

Gates on the same ``analysis.is_qualified_lead`` boolean RR-7's HubSpot sync
gates on (see that module's docstring for why the in-memory ``CallAnalysis``
value is used directly rather than re-derived from ``qualification_score``
or summary text) — plus one more precondition RR-7 doesn't need: an SMS
needs ``Lead.phone`` to exist at all. A qualified lead with no phone on file
(e.g. only an email was captured) is skipped; there's no HubSpot-style
fallback identifier to use instead.

## Message content

Two variants, chosen by ``analysis.appointment_booked``:

- **Booked**: a confirmation naming the actual appointment time, looked up
  as the ``Appointment`` row for this ``call_id`` (not re-derived from
  anything on ``CallAnalysis`` itself, which only carries the boolean, not a
  time) and rendered in the business's local timezone via
  ``app.scheduling.from_utc_naive`` rather than a bare UTC timestamp a
  caller has no reason to expect.
- **Not booked**: a "pick a time" message with the booking link, or, when
  no link is configured, a note that the team will call to schedule.

Both end with "Reply STOP to opt out." — standard SMS compliance practice,
not optional polish; this repo doesn't register with/configure a carrier's
opt-out program (that needs a live account), but the message text itself is
free and worth including regardless.

## The booking link is a documented placeholder, not a working URL

There is no real booking page yet (that's RR-10, explicitly out of scope
here) and this project never deploys live (README's Deployment policy) — so
any URL in this message is inherently non-functional right now. Rather than
fabricate something that *looks* like a real link (which would be the
dishonest version of this task), the base URL is fully configurable via
``BOOKING_LINK_BASE_URL`` (documented in ``.env.example`` as exactly that: a
placeholder for wherever RR-10's eventual booking page would be hosted, not
a live link in this demo) and this limitation is called out in the README
rather than shipped silently.

The query param identifying the lead is ``lead_id=<Lead.id>`` — the lead's
own surrogate primary key, not a freshly-minted opaque token. Deliberately:
a lead id is an internal integer, not personally identifying on its own (no
phone/email/name in the URL), and since nothing on the other end of this
link exists yet to resolve a token against, minting and persisting a
separate opaque-token column would be machinery built for a consumer that
isn't there — RR-10's actual implementation might reasonably replace this
with a signed/opaque token once there's a real endpoint validating it, but
that's its call to make, not this task's to guess at.

## Idempotency

Same ``action_log`` pattern as RR-7: an ``ActionLog`` row keyed
``f"sms_outbound:{call_id}"`` is inserted *before* calling Twilio, so a
retried trigger for the same call (e.g. ``run_call_analysis`` invoked twice
for one ``call_id``) is caught by the unique constraint and never sends
twice. Unlike HubSpot's upsert-by-email-or-phone (a *second*, independent
idempotency layer there), there's no equivalent "Twilio-side" dedupe for
SMS sends — this one ``action_log`` layer is the only guard, which is
sufficient for the one duplicate scenario this system actually produces
(a replayed trigger for the same ``call_id``), not a guard against the same
*person* being texted twice from two different calls (RR-7's HubSpot
contact merge has no SMS analogue in this scope, and isn't needed for one:
two different calls are two different follow-ups, which is correct, not a
bug).
"""

from __future__ import annotations

import logging
import os

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import scheduling
from app.models import ActionLog, Appointment, Call, Lead, SmsMessage
from app.post_call_analysis import CallAnalysis
from app.twilio_client import TwilioClient, TwilioError

logger = logging.getLogger("ringroute")


def _booking_link(lead: Lead) -> str | None:
    """The booking/reschedule link for this lead, or None if none is configured.

    Without ``BOOKING_LINK_BASE_URL`` the message leaves the link out entirely
    rather than sending a placeholder (an earlier version glued
    "(booking link not configured)?lead_id=N" into a real, screen-recorded
    SMS, which read as broken).
    """
    base_url = os.environ.get("BOOKING_LINK_BASE_URL")
    if not base_url:
        return None
    return f"{base_url.rstrip('/')}?lead_id={lead.id}"


def _compose_message(lead: Lead, analysis: CallAnalysis, appointment: Appointment | None) -> str:
    greeting = f"Hi {lead.name}" if lead.name else "Hi"
    link = _booking_link(lead)

    if analysis.appointment_booked and appointment is not None:
        local_start = scheduling.from_utc_naive(appointment.start_time)
        # Portable strftime directives only (no "%-d"/"%-I", which glibc
        # supports but aren't part of the standard and aren't guaranteed
        # elsewhere) — a leading zero on the day/hour is a fine tradeoff for
        # not depending on platform-specific strftime behavior.
        when = local_start.strftime("%A, %B %d at %I:%M %p %Z")
        change = f"Need to change it? {link} " if link else "Need to change it? Just give us a call. "
        body = f"{greeting}, this confirms your appointment for {when}. {change}Reply STOP to opt out."
    else:
        next_step = (
            f"Pick a time that works for you here: {link} "
            if link
            else "A member of our team will call you shortly to find a time. "
        )
        body = f"{greeting}, thanks for calling! {next_step}Reply STOP to opt out."
    return body


def _get_appointment(db: Session, call_id: int) -> Appointment | None:
    return db.query(Appointment).filter(Appointment.call_id == call_id).one_or_none()


def _get_twilio_client() -> TwilioClient | None:
    account_sid = os.environ.get("TWILIO_ACCOUNT_SID")
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN")
    if not account_sid or not auth_token:
        return None
    return TwilioClient(account_sid, auth_token)


def send_sms_for_call(
    db: Session,
    call_row: Call,
    analysis: CallAnalysis,
    *,
    client: TwilioClient | None = None,
) -> None:
    """Send the post-call follow-up SMS for ``call_row``, iff ``analysis``
    says it's qualified and the lead has a phone number on file.

    Never raises: called from the same background-task path as the LLM
    analysis and HubSpot sync it runs alongside, with the same "log and
    swallow" failure contract documented in
    ``app.post_call_analysis.run_call_analysis``.
    """
    if not analysis.is_qualified_lead:
        logger.info("Call %s is not a qualified lead; skipping SMS follow-up", call_row.id)
        return

    lead = db.query(Lead).filter(Lead.call_id == call_row.id).one_or_none()
    if lead is None:
        logger.warning("Call %s is qualified but has no Lead row; skipping SMS follow-up", call_row.id)
        return

    if not lead.phone:
        logger.info("Call %s qualified lead has no phone on file; skipping SMS follow-up (lead_id=%s)", call_row.id, lead.id)
        return

    # Idempotency: one send attempt per call_id, ever. Inserted only now
    # (after the qualification/phone checks above), matching RR-7's
    # HubSpot-sync pattern — a call that was never going to send anything
    # has nothing to deduplicate.
    external_event_id = f"sms_outbound:{call_row.id}"
    action_log = ActionLog(event_type="sms_outbound", external_event_id=external_event_id, call_id=call_row.id)
    db.add(action_log)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.info("SMS follow-up already sent for call_id=%s; not retrying", call_row.id)
        return

    twilio = client
    if twilio is None:
        twilio = _get_twilio_client()
        if twilio is None:
            logger.error(
                "TWILIO_ACCOUNT_SID/TWILIO_AUTH_TOKEN not configured; cannot send SMS for call_id=%s", call_row.id
            )
            return

    from_number = os.environ.get("TWILIO_FROM_NUMBER")
    if not from_number:
        logger.error("TWILIO_FROM_NUMBER is not configured; cannot send SMS for call_id=%s", call_row.id)
        return

    appointment = _get_appointment(db, call_row.id) if analysis.appointment_booked else None
    body = _compose_message(lead, analysis, appointment)

    try:
        message_sid = twilio.send_sms(to=lead.phone, from_=from_number, body=body)
    except TwilioError:
        logger.exception("SMS follow-up send failed for call_id=%s", call_row.id)
        return

    sms_message = SmsMessage(
        direction="outbound",
        lead_id=lead.id,
        call_id=call_row.id,
        from_number=from_number,
        to_number=lead.phone,
        body=body,
        twilio_message_sid=message_sid,
    )
    db.add(sms_message)
    db.commit()
