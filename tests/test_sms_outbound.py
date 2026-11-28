"""Tests for RR-8 outbound SMS: message content for both appointment-booked
and not-booked cases, `sms_messages` row creation, the qualification/phone
gates, idempotency against a repeated trigger, and independence from the
HubSpot sync chained alongside it.

Uses a fake Twilio client (no network, no account needed) and an in-memory
SQLite DB, same no-live-account discipline as RR-7's own tests.
"""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import sms_outbound
from app.models import ActionLog, Appointment, Base, Call, Lead, SmsMessage
from app.post_call_analysis import CallAnalysis


class FakeTwilioClient:
    """Stand-in for ``TwilioClient`` — records every call so tests can
    assert both the request shape and the call count."""

    def __init__(self, sid: str = "SM-fake-1"):
        self.sid = sid
        self.send_calls: list[dict] = []

    def send_sms(self, *, to, from_, body):
        self.send_calls.append({"to": to, "from_": from_, "body": body})
        return self.sid


def _analysis(is_qualified_lead: bool = True, appointment_booked: bool = False, **overrides) -> CallAnalysis:
    defaults = dict(
        qualification_score=0.9,
        summary="Caller wants an emergency plumbing repair.",
        is_qualified_lead=is_qualified_lead,
        caller_name="Jane Doe",
        callback_number="555-0100",
        service_requested="plumbing repair",
        urgency="emergency",
        appointment_booked=appointment_booked,
    )
    defaults.update(overrides)
    return CallAnalysis(**defaults)


@pytest.fixture()
def sqlite_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+15550000000")
    monkeypatch.setenv("BOOKING_LINK_BASE_URL", "https://example.invalid/book")


def _make_call_with_lead(session_factory, *, phone="+15550100000", name="Jane Doe", appointment_start=None):
    db = session_factory()
    call_row = Call(retell_call_id="call-1", status="ended", started_at=datetime.utcnow())
    db.add(call_row)
    db.commit()
    db.refresh(call_row)

    lead = Lead(call_id=call_row.id, name=name, phone=phone)
    db.add(lead)
    db.commit()
    db.refresh(lead)

    if appointment_start is not None:
        appointment = Appointment(
            call_id=call_row.id,
            lead_id=lead.id,
            start_time=appointment_start,
            end_time=appointment_start,
            status="booked",
        )
        db.add(appointment)
        db.commit()

    call_id = call_row.id
    lead_id = lead.id
    db.close()
    return call_id, lead_id


# --- 1. Booked case: confirmation message names the actual appointment time ---


def test_booked_appointment_sends_confirmation_with_time(sqlite_session_factory):
    # 2026-07-06 17:00 UTC == 2026-07-06 10:00 America/Los_Angeles (PDT,
    # UTC-7, well within DST) — a Monday business-hours slot.
    appointment_start = datetime(2026, 7, 6, 17, 0, 0)
    call_id, lead_id = _make_call_with_lead(sqlite_session_factory, appointment_start=appointment_start)
    fake = FakeTwilioClient(sid="SM-confirm-1")

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.id == call_id).one()
    sms_outbound.send_sms_for_call(db, call_row, _analysis(appointment_booked=True), client=fake)

    assert len(fake.send_calls) == 1
    sent = fake.send_calls[0]
    assert sent["to"] == "+15550100000"
    assert sent["from_"] == "+15550000000"
    assert "confirms your appointment" in sent["body"]
    assert "10:00 AM" in sent["body"]  # local business-hours time, not bare UTC
    assert "Monday, July 06" in sent["body"]
    assert "lead_id=" + str(lead_id) in sent["body"]
    assert "Reply STOP to opt out." in sent["body"]
    db.close()


# --- 2. Not-booked case: "pick a time" message with the booking link ---


def test_not_booked_sends_booking_link_message(sqlite_session_factory):
    call_id, lead_id = _make_call_with_lead(sqlite_session_factory)
    fake = FakeTwilioClient()

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.id == call_id).one()
    sms_outbound.send_sms_for_call(db, call_row, _analysis(appointment_booked=False), client=fake)

    assert len(fake.send_calls) == 1
    sent = fake.send_calls[0]
    assert "confirms your appointment" not in sent["body"]
    assert "Pick a time that works for you" in sent["body"]
    assert f"https://example.invalid/book?lead_id={lead_id}" in sent["body"]
    assert "Reply STOP to opt out." in sent["body"]
    db.close()


# --- 3. An sms_messages row is created on a successful send ---


def test_successful_send_creates_sms_messages_row(sqlite_session_factory):
    call_id, lead_id = _make_call_with_lead(sqlite_session_factory)
    fake = FakeTwilioClient(sid="SM-logged-1")

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.id == call_id).one()
    sms_outbound.send_sms_for_call(db, call_row, _analysis(appointment_booked=False), client=fake)
    db.close()

    db = sqlite_session_factory()
    row = db.query(SmsMessage).filter(SmsMessage.call_id == call_id).one()
    assert row.direction == "outbound"
    assert row.lead_id == lead_id
    assert row.to_number == "+15550100000"
    assert row.from_number == "+15550000000"
    assert row.twilio_message_sid == "SM-logged-1"
    assert "Pick a time" in row.body
    db.close()


# --- 4. A repeat trigger for the same call does not send twice ---


def test_repeat_trigger_for_same_call_does_not_send_twice(sqlite_session_factory):
    call_id, _ = _make_call_with_lead(sqlite_session_factory)
    fake = FakeTwilioClient()

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.id == call_id).one()

    sms_outbound.send_sms_for_call(db, call_row, _analysis(), client=fake)
    sms_outbound.send_sms_for_call(db, call_row, _analysis(), client=fake)  # simulated replay

    assert len(fake.send_calls) == 1  # NOT sent a second time
    assert db.query(ActionLog).filter(ActionLog.event_type == "sms_outbound").count() == 1
    assert db.query(SmsMessage).filter(SmsMessage.call_id == call_id).count() == 1
    db.close()


# --- 5. An unqualified lead gets no SMS at all ---


def test_unqualified_lead_sends_no_sms(sqlite_session_factory):
    call_id, _ = _make_call_with_lead(sqlite_session_factory)
    fake = FakeTwilioClient()

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.id == call_id).one()
    sms_outbound.send_sms_for_call(db, call_row, _analysis(is_qualified_lead=False), client=fake)

    assert fake.send_calls == []
    assert db.query(ActionLog).filter(ActionLog.event_type == "sms_outbound").count() == 0
    assert db.query(SmsMessage).count() == 0
    db.close()


# --- 6. A lead with no phone on file gets no SMS at all ---


def test_lead_with_no_phone_sends_no_sms(sqlite_session_factory):
    call_id, _ = _make_call_with_lead(sqlite_session_factory, phone=None)
    fake = FakeTwilioClient()

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.id == call_id).one()
    sms_outbound.send_sms_for_call(db, call_row, _analysis(), client=fake)

    assert fake.send_calls == []
    assert db.query(ActionLog).filter(ActionLog.event_type == "sms_outbound").count() == 0
    db.close()


# --- 7. Chained end-to-end through run_call_analysis, independent of HubSpot ---


def test_run_call_analysis_sends_sms_even_when_hubspot_sync_fails(sqlite_session_factory, monkeypatch):
    """The core RR-8 chaining requirement: SMS must not depend on HubSpot sync
    succeeding. Simulates a HubSpot failure (no access token configured, no
    client passed) and confirms the SMS still goes out."""
    import app.post_call_analysis as post_call_analysis

    call_id, lead_id = _make_call_with_lead(sqlite_session_factory)
    monkeypatch.delenv("HUBSPOT_ACCESS_TOKEN", raising=False)

    fake_openai = _FakeOpenAIClient(
        {
            "qualification_score": 0.9,
            "summary": "Caller Jane Doe needs an emergency plumbing repair.",
            "is_qualified_lead": True,
            "caller_name": "Jane Doe",
            "callback_number": "555-0100",
            "service_requested": "plumbing repair",
            "urgency": "emergency",
            "appointment_booked": False,
        }
    )
    fake_sms = FakeTwilioClient(sid="SM-e2e-1")

    post_call_analysis.run_call_analysis(
        call_id,
        "Caller: I have a burst pipe, need someone today.",
        client=fake_openai,
        session_factory=sqlite_session_factory,
        hubspot_client=None,  # HubSpot sync will fail closed (no token) — must not block SMS
        sms_client=fake_sms,
    )

    assert len(fake_sms.send_calls) == 1  # sent despite HubSpot sync failing closed

    db = sqlite_session_factory()
    lead = db.query(Lead).filter(Lead.call_id == call_id).one()
    assert lead.crm_synced is False  # confirms HubSpot really did fail/skip
    assert db.query(SmsMessage).filter(SmsMessage.lead_id == lead_id).count() == 1
    db.close()


class _FakeMessage:
    def __init__(self, content, refusal=None):
        self.content = content
        self.refusal = refusal


class _FakeChoice:
    def __init__(self, message, finish_reason="stop"):
        self.message = message
        self.finish_reason = finish_reason


class _FakeResponse:
    def __init__(self, choices):
        self.choices = choices


class _FakeCompletions:
    """Stand-in for ``client.chat.completions`` — records every ``create()``
    call so tests can assert both the request shape and the call count."""

    def __init__(self, result: dict):
        self.result = result
        self.create_calls: list[dict] = []

    def create(self, **kwargs):
        self.create_calls.append(kwargs)
        return _FakeResponse([_FakeChoice(_FakeMessage(json.dumps(self.result)))])


class _FakeOpenAIClient:
    def __init__(self, result: dict):
        self.chat = SimpleNamespace(completions=_FakeCompletions(result))


# --- Without BOOKING_LINK_BASE_URL the message has no link or placeholder ---


@pytest.mark.parametrize("booked", [True, False])
def test_no_booking_link_configured_reads_cleanly(sqlite_session_factory, monkeypatch, booked):
    monkeypatch.delenv("BOOKING_LINK_BASE_URL", raising=False)
    appointment_start = datetime(2026, 7, 6, 17, 0) if booked else None
    call_id, _ = _make_call_with_lead(sqlite_session_factory, appointment_start=appointment_start)
    fake = FakeTwilioClient()

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.id == call_id).one()
    sms_outbound.send_sms_for_call(db, call_row, _analysis(appointment_booked=booked), client=fake)

    body = fake.send_calls[0]["body"]
    assert "lead_id" not in body
    assert "not configured" not in body
    assert "?" not in body.replace("Need to change it?", "")
    assert ("Just give us a call." in body) if booked else ("will call you shortly" in body)
    db.close()
