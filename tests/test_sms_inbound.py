"""Tests for RR-8 inbound SMS: webhook-level signature verification (valid
accepted + logged, invalid rejected) and the scoped-down reply-handling
logic (a "yes" reply confirms a matching unconfirmed appointment; a reply
with no matching appointment/lead is just logged, no crash).

Webhook-level tests drive the real ``/webhook/twilio-sms`` FastAPI route
with Starlette's ``TestClient`` (same approach as
``tests/test_post_call_analysis.py``'s Retell webhook tests); unit-level
tests call ``app.sms_inbound.handle_inbound_sms`` directly. In-memory SQLite,
same no-live-account discipline as every other integration here.
"""

import base64
import hashlib
import hmac
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.main as main
from app.db import get_db
from app.models import ActionLog, Appointment, Base, Call, Lead, SmsMessage
from app.sms_inbound import handle_inbound_sms

TWILIO_AUTH_TOKEN = "test-twilio-auth-token"


def _sign(url: str, params: dict, auth_token: str = TWILIO_AUTH_TOKEN) -> str:
    string_to_sign = url
    for key in sorted(params.keys()):
        string_to_sign += key + str(params[key])
    digest = hmac.new(auth_token.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("utf-8")


@pytest.fixture()
def sqlite_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture()
def test_client(sqlite_session_factory, monkeypatch):
    def override_get_db():
        db = sqlite_session_factory()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setenv("TWILIO_AUTH_TOKEN", TWILIO_AUTH_TOKEN)
    main.app.dependency_overrides[get_db] = override_get_db
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()


def _make_lead_with_appointment(session_factory, *, phone="+15550100000", status="booked"):
    db = session_factory()
    call_row = Call(retell_call_id="call-1", status="ended", started_at=datetime.utcnow())
    db.add(call_row)
    db.commit()
    db.refresh(call_row)

    lead = Lead(call_id=call_row.id, name="Jane Doe", phone=phone)
    db.add(lead)
    db.commit()
    db.refresh(lead)

    appointment = Appointment(
        call_id=call_row.id,
        lead_id=lead.id,
        start_time=datetime(2026, 7, 6, 17, 0, 0),
        end_time=datetime(2026, 7, 6, 18, 0, 0),
        status=status,
    )
    db.add(appointment)
    db.commit()
    db.refresh(appointment)

    ids = (lead.id, appointment.id)
    db.close()
    return ids


# --- 1. A validly-signed inbound message is accepted and logged ---


def test_valid_signature_accepted_and_logged(test_client, sqlite_session_factory):
    lead_id, _ = _make_lead_with_appointment(sqlite_session_factory)

    url = "http://testserver/webhook/twilio-sms"
    form = {"From": "+15550100000", "To": "+15559999999", "Body": "thanks!", "MessageSid": "SM-in-1"}
    signature = _sign(url, form)

    response = test_client.post("/webhook/twilio-sms", data=form, headers={"X-Twilio-Signature": signature})

    assert response.status_code == 200
    assert "<Response" in response.text  # empty TwiML

    db = sqlite_session_factory()
    row = db.query(SmsMessage).filter(SmsMessage.twilio_message_sid == "SM-in-1").one()
    assert row.direction == "inbound"
    assert row.lead_id == lead_id
    assert row.body == "thanks!"
    db.close()


# --- 2. An invalidly-signed inbound message is rejected ---


def test_invalid_signature_rejected(test_client, sqlite_session_factory):
    _make_lead_with_appointment(sqlite_session_factory)

    form = {"From": "+15550100000", "To": "+15559999999", "Body": "yes", "MessageSid": "SM-bad-1"}
    response = test_client.post(
        "/webhook/twilio-sms", data=form, headers={"X-Twilio-Signature": "obviously-not-valid"}
    )

    assert response.status_code == 401

    db = sqlite_session_factory()
    assert db.query(SmsMessage).count() == 0  # never reached handle_inbound_sms
    db.close()


# --- 3. A "yes" reply confirms a matching unconfirmed booked appointment ---


def test_yes_reply_confirms_matching_appointment(sqlite_session_factory):
    lead_id, appointment_id = _make_lead_with_appointment(sqlite_session_factory, status="booked")

    db = sqlite_session_factory()
    handle_inbound_sms(
        db,
        {"From": "+15550100000", "To": "+15559999999", "Body": "Yes!", "MessageSid": "SM-yes-1"},
    )
    db.close()

    db = sqlite_session_factory()
    appointment = db.query(Appointment).filter(Appointment.id == appointment_id).one()
    assert appointment.status == "confirmed"

    logged = db.query(SmsMessage).filter(SmsMessage.twilio_message_sid == "SM-yes-1").one()
    assert logged.lead_id == lead_id
    assert logged.direction == "inbound"
    db.close()


# --- 4. A reply with no matching lead/appointment is just logged, no crash ---


def test_reply_with_no_matching_lead_logs_with_no_crash(sqlite_session_factory):
    db = sqlite_session_factory()
    # No Lead at all exists for this phone number.
    handle_inbound_sms(
        db,
        {"From": "+15559999111", "To": "+15559999999", "Body": "yes", "MessageSid": "SM-nomatch-1"},
    )

    row = db.query(SmsMessage).filter(SmsMessage.twilio_message_sid == "SM-nomatch-1").one()
    assert row.lead_id is None
    assert row.direction == "inbound"
    assert db.query(Appointment).count() == 0  # nothing to have touched
    db.close()


def test_reply_with_lead_but_no_appointment_logs_with_no_crash(sqlite_session_factory):
    db = sqlite_session_factory()
    call_row = Call(retell_call_id="call-no-appt", status="ended", started_at=datetime.utcnow())
    db.add(call_row)
    db.commit()
    db.refresh(call_row)
    lead = Lead(call_id=call_row.id, name="No Appt", phone="+15550199999")
    db.add(lead)
    db.commit()
    db.refresh(lead)
    lead_id = lead.id

    handle_inbound_sms(
        db,
        {"From": "+15550199999", "To": "+15559999999", "Body": "yes", "MessageSid": "SM-noappt-1"},
    )

    row = db.query(SmsMessage).filter(SmsMessage.twilio_message_sid == "SM-noappt-1").one()
    assert row.lead_id == lead_id
    assert db.query(Appointment).count() == 0
    db.close()


# --- 5. A non-confirmation reply is logged with no state change ---


def test_non_confirmation_reply_is_logged_without_confirming(sqlite_session_factory):
    _, appointment_id = _make_lead_with_appointment(sqlite_session_factory, status="booked")

    db = sqlite_session_factory()
    handle_inbound_sms(
        db,
        {"From": "+15550100000", "To": "+15559999999", "Body": "can I reschedule?", "MessageSid": "SM-other-1"},
    )

    appointment = db.query(Appointment).filter(Appointment.id == appointment_id).one()
    assert appointment.status == "booked"  # unchanged
    assert db.query(SmsMessage).filter(SmsMessage.twilio_message_sid == "SM-other-1").count() == 1
    db.close()


# --- 6. A retried webhook delivery for the same MessageSid is not reprocessed ---


def test_duplicate_message_sid_not_reprocessed(sqlite_session_factory):
    _, appointment_id = _make_lead_with_appointment(sqlite_session_factory, status="booked")

    db = sqlite_session_factory()
    params = {"From": "+15550100000", "To": "+15559999999", "Body": "yes", "MessageSid": "SM-dup-1"}
    handle_inbound_sms(db, params)
    handle_inbound_sms(db, params)  # simulated Twilio retry

    assert db.query(SmsMessage).filter(SmsMessage.twilio_message_sid == "SM-dup-1").count() == 1
    assert db.query(ActionLog).filter(ActionLog.event_type == "sms_inbound").count() == 1
    db.close()
