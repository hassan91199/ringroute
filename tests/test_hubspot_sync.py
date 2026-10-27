"""Tests for RR-7 HubSpot sync: request shaping, success-path field updates,
the qualification gate, and idempotency against a repeated sync trigger for
the same call.

Uses a fake HubSpot client (no network, no token needed) and an in-memory
SQLite DB, same no-live-account discipline as RR-4/RR-5/RR-6's own tests.
"""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import hubspot_sync
from app.models import ActionLog, Base, Call, Lead
from app.post_call_analysis import CallAnalysis


class FakeHubSpotClient:
    """Stand-in for ``HubSpotClient`` — records every call so tests can
    assert both the request shape and the call count."""

    def __init__(self, contact_id: str = "hs-contact-1"):
        self.contact_id = contact_id
        self.upsert_calls: list[dict] = []
        self.note_calls: list[dict] = []

    def upsert_contact(self, *, email, phone, name):
        self.upsert_calls.append({"email": email, "phone": phone, "name": name})
        return self.contact_id

    def create_note(self, *, contact_id, body_text, timestamp=None):
        self.note_calls.append({"contact_id": contact_id, "body_text": body_text})
        return "hs-note-1"


def _analysis(is_qualified_lead: bool = True, **overrides) -> CallAnalysis:
    defaults = dict(
        qualification_score=0.9,
        summary="Caller wants an emergency plumbing repair and booked a slot.",
        is_qualified_lead=is_qualified_lead,
        caller_name="Jane Doe",
        callback_number="555-0100",
        service_requested="plumbing repair",
        urgency="emergency",
        appointment_booked=True,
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


def _make_call_with_lead(session_factory, *, email="jane@example.com", phone="555-0100", name="Jane Doe"):
    db = session_factory()
    call_row = Call(retell_call_id="call-1", status="ended", started_at=datetime.utcnow())
    db.add(call_row)
    db.commit()
    db.refresh(call_row)

    lead = Lead(call_id=call_row.id, name=name, phone=phone, email=email)
    db.add(lead)
    db.commit()

    call_id = call_row.id
    db.close()
    return call_id


# --- 1. A qualified lead's data is correctly shaped into the HubSpot request(s) ---


def test_qualified_lead_shapes_hubspot_request_correctly(sqlite_session_factory):
    call_id = _make_call_with_lead(sqlite_session_factory, email="jane@example.com", phone="555-0100", name="Jane Doe")
    fake = FakeHubSpotClient(contact_id="hs-contact-42")

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.id == call_id).one()
    hubspot_sync.sync_lead_to_hubspot(db, call_row, _analysis(), client=fake)

    assert len(fake.upsert_calls) == 1
    assert fake.upsert_calls[0] == {"email": "jane@example.com", "phone": "555-0100", "name": "Jane Doe"}

    assert len(fake.note_calls) == 1
    note = fake.note_calls[0]
    assert note["contact_id"] == "hs-contact-42"
    assert "Caller wants an emergency plumbing repair and booked a slot." in note["body_text"]
    assert "Service requested: plumbing repair" in note["body_text"]
    assert "Urgency: emergency" in note["body_text"]
    assert "Appointment booked on call: yes" in note["body_text"]
    db.close()


# --- 2. Lead.hubspot_contact_id/crm_synced/crm_synced_at get set correctly ---


def test_successful_sync_updates_lead_fields(sqlite_session_factory):
    call_id = _make_call_with_lead(sqlite_session_factory)
    fake = FakeHubSpotClient(contact_id="hs-contact-99")

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.id == call_id).one()
    hubspot_sync.sync_lead_to_hubspot(db, call_row, _analysis(), client=fake)
    db.close()

    db = sqlite_session_factory()
    lead = db.query(Lead).filter(Lead.call_id == call_id).one()
    assert lead.hubspot_contact_id == "hs-contact-99"
    assert lead.crm_synced is True
    assert lead.crm_synced_at is not None
    db.close()


# --- 3. An unqualified lead does NOT trigger a HubSpot call at all ---


def test_unqualified_lead_does_not_call_hubspot(sqlite_session_factory):
    call_id = _make_call_with_lead(sqlite_session_factory)
    fake = FakeHubSpotClient()

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.id == call_id).one()
    hubspot_sync.sync_lead_to_hubspot(db, call_row, _analysis(is_qualified_lead=False), client=fake)

    assert fake.upsert_calls == []
    assert fake.note_calls == []

    lead = db.query(Lead).filter(Lead.call_id == call_id).one()
    assert lead.crm_synced is False
    assert lead.hubspot_contact_id is None

    # No action_log row either — nothing side-effecting happened to dedupe.
    assert db.query(ActionLog).filter(ActionLog.event_type == "hubspot_sync").count() == 0
    db.close()


# --- 4. A repeat trigger for the same call does not call HubSpot a second time ---


def test_repeat_trigger_for_same_call_does_not_call_hubspot_twice(sqlite_session_factory):
    call_id = _make_call_with_lead(sqlite_session_factory)
    fake = FakeHubSpotClient()

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.id == call_id).one()

    hubspot_sync.sync_lead_to_hubspot(db, call_row, _analysis(), client=fake)
    hubspot_sync.sync_lead_to_hubspot(db, call_row, _analysis(), client=fake)  # simulated replay

    assert len(fake.upsert_calls) == 1  # NOT called a second time
    assert len(fake.note_calls) == 1
    assert db.query(ActionLog).filter(ActionLog.event_type == "hubspot_sync").count() == 1
    db.close()


# --- Bonus: end-to-end through run_call_analysis, chaining both fakes ----


def test_run_call_analysis_chains_hubspot_sync_end_to_end(sqlite_session_factory, monkeypatch):
    import app.post_call_analysis as post_call_analysis

    call_id = _make_call_with_lead(sqlite_session_factory)

    fake_openai = _FakeOpenAIClient(
        {
            "qualification_score": 0.9,
            "summary": "Caller Jane Doe needs an emergency plumbing repair and booked a slot.",
            "is_qualified_lead": True,
            "caller_name": "Jane Doe",
            "callback_number": "555-0100",
            "service_requested": "plumbing repair",
            "urgency": "emergency",
            "appointment_booked": True,
        }
    )
    fake_hubspot = FakeHubSpotClient(contact_id="hs-contact-e2e")

    post_call_analysis.run_call_analysis(
        call_id,
        "Caller: I have a burst pipe, need someone today.",
        client=fake_openai,
        session_factory=sqlite_session_factory,
        hubspot_client=fake_hubspot,
    )

    assert len(fake_hubspot.upsert_calls) == 1
    assert len(fake_hubspot.note_calls) == 1

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.id == call_id).one()
    assert call_row.is_qualified_lead is True
    lead = db.query(Lead).filter(Lead.call_id == call_id).one()
    assert lead.hubspot_contact_id == "hs-contact-e2e"
    assert lead.crm_synced is True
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
