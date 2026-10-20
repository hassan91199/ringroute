"""Inbound SMS handling (RR-8): what happens once a reply is a validly-signed,
parsed form payload. Signature verification itself lives in
``app/twilio_signature.py``; the webhook endpoint (``/webhook/twilio-sms``)
lives in ``app/main.py``, mirroring where the Retell webhook route lives
relative to its own signature module.

## Scope: deliberately not a conversational SMS bot

This is explicitly scoped down, per the task, to one fixed rule:

- Log every validly-signed inbound message into ``sms_messages``, always.
- If the lookup finds a ``Lead`` by ``From`` number, **and** the message
  body looks like a yes/confirm reply (case-insensitive match against a
  short fixed word list — not an LLM call, not fuzzy matching), **and**
  there's a ``booked`` (not yet ``confirmed``) ``Appointment`` for that
  lead, mark it ``confirmed``.
- Everything else (no matching lead, a booked-but-already-confirmed
  appointment, a reply that isn't a recognized yes/confirm word, a lead
  with no appointment at all) is just logged, with no reply sent and no
  other state change.

No NLU, no multi-turn conversation, no handling of "STOP"/opt-out replies
(Twilio/carrier-level opt-out handling needs a live, provisioned number to
configure and isn't something this no-live-account demo can set up or
verify — the outbound message's "Reply STOP to opt out" text is included
per standard compliance practice regardless, see
``app/sms_outbound.py``). This is a deliberate scope boundary, not an
oversight: building a free-form SMS conversation handler would be a much
larger task than "send a follow-up and handle a yes/no reply."

## RR-9 reliability-audit fix: let an unexpected error raise, don't swallow it into a 200

Earlier, this function wrapped its entire body in a blanket
``except Exception: logger.exception(...); db.rollback()`` and never
re-raised — on the reasoning that a bug here shouldn't become a 500 that
just makes Twilio retry into the same bug again. In practice this was too
broad: it also swallowed a **transient** failure (a dropped DB connection,
a momentary deadlock) exactly the kind of thing a sender's retry *should*
recover from — and ``app/main.py``'s webhook route always returned the
empty-TwiML 200 regardless, so Twilio was told "delivered and handled" even
when nothing downstream of the signature check actually ran. That's the
"catches too broad an exception and still returns success" failure mode
RR-9's pipeline audit looked for, and this was it.

Now: the two genuinely-expected "nothing more to do" outcomes (no matching
lead, a reply that isn't a recognized confirm word, no unconfirmed booked
appointment to confirm) are still plain early returns, not exceptions — the
same no-op-and-log behavior as before. Anything else (a real, unexpected DB
error) is left to propagate out of this function, through the webhook route
in ``app/main.py``, and into FastAPI's default 500 response — the same
"let the sender decide whether to retry" contract every other webhook/tool
endpoint in this repo already follows (``/webhook/retell``, every
``/tools/*`` endpoint). The one dedupe guard above (the ``action_log``
insert keyed by ``MessageSid``) still runs first and is unaffected, so a
genuine retry after a transient failure is caught correctly: it wasn't
recorded as processed, so it's retried, not silently dropped forever.

## Idempotency

Same ``action_log`` pattern as every other external event in this repo: a
retried Twilio webhook delivery for the same ``MessageSid`` is caught by an
``ActionLog`` row keyed ``f"sms_inbound:{message_sid}"`` *before* anything
else runs, so a replay can't log the same message twice or re-run the
confirm-appointment side effect twice. A message with no ``MessageSid`` at
all (shouldn't happen per Twilio's documented payload, but the field isn't
hard-guaranteed by this code) falls back to processing without that guard,
since there would be no replay key to dedupe on, and the
``sms_messages.twilio_message_sid`` column itself is left ``NULL`` in that
case (allowed — see ``app/models.py``).
"""

from __future__ import annotations

import logging

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import ActionLog, Appointment, Lead, SmsMessage

logger = logging.getLogger("ringroute")

# Case-insensitive, exact (post-strip) match only — not a substring/fuzzy
# check. Deliberately short: this is the entire "reply handling" scope.
_CONFIRMATION_WORDS = {"yes", "y", "confirm", "confirmed", "ok", "okay"}


def _looks_like_confirmation(body: str) -> bool:
    return body.strip().strip(".!").lower() in _CONFIRMATION_WORDS


def handle_inbound_sms(db: Session, params: dict[str, str]) -> None:
    """Process one validly-signed inbound SMS webhook delivery.

    ``params`` is the full parsed form body Twilio posted (``From``, ``To``,
    ``Body``, ``MessageSid``, etc. — see ``app/twilio_signature.py``'s
    docstring for the payload shape this was confirmed against). The
    expected "nothing to do" outcomes return normally and are logged, not
    raised. An unexpected error (e.g. a DB error) is left to propagate to
    the caller (``app/main.py``'s webhook route) rather than being caught
    and swallowed here — see this module's docstring ("RR-9
    reliability-audit fix") for why.
    """
    from_number = params.get("From")
    to_number = params.get("To")
    body = params.get("Body") or ""
    message_sid = params.get("MessageSid")

    if not from_number or not to_number:
        logger.warning("Inbound SMS webhook missing From/To; dropping (MessageSid=%s)", message_sid)
        return

    if message_sid:
        action_log = ActionLog(
            event_type="sms_inbound",
            external_event_id=f"sms_inbound:{message_sid}",
        )
        db.add(action_log)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            logger.info("Duplicate inbound SMS webhook for MessageSid=%s; not reprocessing", message_sid)
            return

    lead = (
        db.query(Lead)
        .filter(Lead.phone == from_number)
        .order_by(Lead.created_at.desc())
        .first()
    )

    sms_message = SmsMessage(
        direction="inbound",
        lead_id=lead.id if lead else None,
        call_id=lead.call_id if lead else None,
        from_number=from_number,
        to_number=to_number,
        body=body,
        twilio_message_sid=message_sid,
    )
    db.add(sms_message)
    db.commit()

    if lead is None:
        logger.info("Inbound SMS from unrecognized number %s; logged with no lead match", from_number)
        return

    if not _looks_like_confirmation(body):
        logger.info("Inbound SMS from lead_id=%s logged; not a recognized confirm reply", lead.id)
        return

    appointment = (
        db.query(Appointment)
        .filter(Appointment.lead_id == lead.id, Appointment.status == "booked")
        .order_by(Appointment.start_time.desc())
        .first()
    )
    if appointment is None:
        logger.info(
            "Inbound confirm reply from lead_id=%s but no unconfirmed booked appointment found; no-op", lead.id
        )
        return

    appointment.status = "confirmed"
    db.add(appointment)
    db.commit()
    logger.info("Appointment %s confirmed via inbound SMS reply from lead_id=%s", appointment.id, lead.id)
