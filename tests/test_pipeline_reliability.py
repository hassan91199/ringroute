"""RR-9 part 2: end-to-end reliability audit tests.

Three things, each targeting a specific finding from the audit (see
``docs/reliability.md``/README's "Reliability notes" for the full writeup):

1. ``/webhook/twilio-sms`` now correctly surfaces an unexpected error as a
   5xx instead of swallowing it into the usual 200 (the bug: ``app.
   sms_inbound.handle_inbound_sms`` used to catch a blanket ``Exception``
   and never re-raise).
2. ``run_call_analysis`` now rolls back its shared ``db`` session after an
   unexpected HubSpot-sync failure, so that failure can't silently poison
   the independent SMS send that follows on the same session (the bug: a
   failed, uncaught commit left the session in a state where the next
   query raises ``PendingRollbackError`` regardless of what caused the
   first failure).
3. A full end-to-end replay test: a realistic sequence of signed Retell
   events/tool calls for one call, posted twice in full (not one event
   replayed in isolation), asserting every idempotency guarantee holds
   across the real call order, not just within one module's own tests.
"""

import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.hubspot_sync as hubspot_sync
import app.main as main
import app.post_call_analysis as post_call_analysis
import app.sms_outbound as sms_outbound
from app.db import get_db
from app.models import ActionLog, Appointment, Base, Call, Lead, SmsMessage
from app.post_call_analysis import CallAnalysis
from app.sms_inbound import handle_inbound_sms

RETELL_API_KEY = "test-retell-key"
TWILIO_AUTH_TOKEN = "test-twilio-auth-token"


def _retell_sign(raw_body: bytes, api_key: str = RETELL_API_KEY, timestamp_ms: int | None = None) -> str:
    timestamp_ms = timestamp_ms if timestamp_ms is not None else int(time.time() * 1000)
    digest = hmac.new(api_key.encode("utf-8"), digestmod=hashlib.sha256)
    digest.update(raw_body + str(timestamp_ms).encode("utf-8"))
    return f"v={timestamp_ms},d={digest.hexdigest()}"


def _twilio_sign(url: str, params: dict, auth_token: str = TWILIO_AUTH_TOKEN) -> str:
    import base64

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

    monkeypatch.setattr(main, "RETELL_API_KEY", RETELL_API_KEY)
    monkeypatch.setenv("RETELL_API_KEY", RETELL_API_KEY)
    monkeypatch.setattr(post_call_analysis, "SessionLocal", sqlite_session_factory)
    main.app.dependency_overrides[get_db] = override_get_db
    yield TestClient(main.app, raise_server_exceptions=False)
    main.app.dependency_overrides.clear()


# === 1. /webhook/twilio-sms surfaces an unexpected error as a 5xx ===========


def test_handle_inbound_sms_propagates_unexpected_error(sqlite_session_factory, monkeypatch):
    """Unit level: a real, unexpected DB error during processing (not one of
    the documented early-return cases) is no longer swallowed — it
    propagates out of ``handle_inbound_sms``."""
    db = sqlite_session_factory()
    original_commit = db.commit
    call_count = {"n": 0}

    def flaky_commit():
        call_count["n"] += 1
        if call_count["n"] == 2:  # the sms_messages insert commit, not the action_log dedupe commit
            raise RuntimeError("simulated transient DB error")
        return original_commit()

    monkeypatch.setattr(db, "commit", flaky_commit)

    with pytest.raises(RuntimeError, match="simulated transient DB error"):
        handle_inbound_sms(
            db, {"From": "+15550100000", "To": "+15559999999", "Body": "hi", "MessageSid": "SM-flaky-1"}
        )


def test_webhook_twilio_sms_returns_500_not_200_on_unexpected_error(test_client, monkeypatch):
    """Webhook level: ``app/main.py``'s route doesn't catch this either, so
    FastAPI's default 500 reaches Twilio — not the usual empty-TwiML 200,
    which would have told Twilio "delivered and handled" when it wasn't."""
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", TWILIO_AUTH_TOKEN)

    def _raise(db, params):
        raise RuntimeError("simulated bug")

    monkeypatch.setattr(main, "handle_inbound_sms", _raise)

    url = "http://testserver/webhook/twilio-sms"
    form = {"From": "+15550100000", "To": "+15559999999", "Body": "yes", "MessageSid": "SM-500-1"}
    signature = _twilio_sign(url, form)

    response = test_client.post("/webhook/twilio-sms", data=form, headers={"X-Twilio-Signature": signature})
    assert response.status_code == 500


# === 2. An unexpected HubSpot failure can't poison the shared session's later SMS send ===


class _FakeHubSpotClientThatCorruptsTheSharedSession:
    """Simulates a HubSpot sync hitting an unexpected (non-``HubSpotError``)
    DB problem partway through — not the documented ``action_log`` dedupe
    conflict ``sync_lead_to_hubspot`` already handles, but something neither
    module anticipated. Forces ``sync_lead_to_hubspot``'s own final
    ``db.commit()`` (persisting ``lead.hubspot_contact_id``) to fail with an
    uncaught ``IntegrityError`` by inserting a duplicate ``action_log`` row
    behind its back, reproducing the real failure mode this test guards
    against: a failed commit leaves the *session* unusable until something
    calls ``.rollback()`` on it.
    """

    def __init__(self, db, call_id: int, contact_id: str = "hs-corrupt-1"):
        self.db = db
        self.call_id = call_id
        self.contact_id = contact_id

    def upsert_contact(self, *, email, phone, name):
        return self.contact_id

    def create_note(self, *, contact_id, body_text, timestamp=None):
        # A duplicate of the action_log row sync_lead_to_hubspot already
        # inserted for this call's hubspot_sync attempt — left pending so
        # the *next* commit (sync_lead_to_hubspot's own, unguarded one) is
        # the one that fails.
        self.db.add(
            ActionLog(event_type="hubspot_sync", external_event_id=f"hubspot_sync:{self.call_id}", call_id=self.call_id)
        )
        return "note-corrupt-1"


def _analysis(**overrides) -> CallAnalysis:
    defaults = dict(
        qualification_score=0.9,
        summary="Caller wants an emergency plumbing repair.",
        is_qualified_lead=True,
        caller_name="Jane Doe",
        callback_number="555-0100",
        service_requested="plumbing repair",
        urgency="emergency",
        appointment_booked=False,
    )
    defaults.update(overrides)
    return CallAnalysis(**defaults)


def test_unexpected_hubspot_failure_does_not_block_sms_on_shared_session(sqlite_session_factory, monkeypatch):
    """Drives the real ``run_call_analysis`` orchestration (not a manual
    reproduction of its try/except shape) with a HubSpot client that forces
    an unexpected, uncaught DB error on the shared session, and confirms the
    independent SMS send still goes out. Without the ``db.rollback()`` fix
    in ``run_call_analysis``'s ``except`` block around ``sync_lead_to_
    hubspot``, this fails with ``sqlalchemy.exc.PendingRollbackError``
    raised out of ``send_sms_for_call``'s first query on the poisoned
    session — confirmed by temporarily reverting the fix locally.
    """
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+15550000000")
    monkeypatch.setenv("BOOKING_LINK_BASE_URL", "https://example.invalid/book")

    db = sqlite_session_factory()
    call_row = Call(retell_call_id="call-corrupt-1", status="ended", started_at=datetime.utcnow())
    db.add(call_row)
    db.commit()
    db.refresh(call_row)
    lead = Lead(call_id=call_row.id, name="Jane Doe", phone="+15550100000", email="jane@example.com")
    db.add(lead)
    db.commit()
    call_id = call_row.id
    db.close()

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
    fake_sms = _FakeTwilioClient(sid="SM-after-corruption-1")

    # run_call_analysis opens its own session via `session_factory()` — to
    # let the fake HubSpot client corrupt that *exact* session (reproducing
    # a real same-session failure, not a different connection), pass a
    # factory that always returns one single, pre-opened session instead of
    # the usual sessionmaker. run_call_analysis doesn't care either way: it
    # only ever calls `session_factory()` as a zero-arg callable.
    shared_db = sqlite_session_factory()

    def _single_session_factory():
        return shared_db

    fake_hubspot = _FakeHubSpotClientThatCorruptsTheSharedSession(shared_db, call_id)

    post_call_analysis.run_call_analysis(
        call_id,
        "Caller: I have a burst pipe, need someone today.",
        client=fake_openai,
        session_factory=_single_session_factory,
        hubspot_client=fake_hubspot,
        sms_client=fake_sms,
    )

    assert len(fake_sms.send_calls) == 1  # NOT silently skipped by a poisoned session

    db = sqlite_session_factory()
    lead = db.query(Lead).filter(Lead.call_id == call_id).one()
    assert lead.crm_synced is False  # confirms HubSpot sync really did fail, not just skip
    db.close()


# === 3. End-to-end replay: a realistic multi-step sequence, posted twice ====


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


class _FakeHubSpotClient:
    def __init__(self, contact_id="hs-e2e-1"):
        self.contact_id = contact_id
        self.upsert_calls: list[dict] = []
        self.note_calls: list[dict] = []

    def upsert_contact(self, *, email, phone, name):
        self.upsert_calls.append({"email": email, "phone": phone, "name": name})
        return self.contact_id

    def create_note(self, *, contact_id, body_text, timestamp=None):
        self.note_calls.append({"contact_id": contact_id, "body_text": body_text})
        return "note-e2e-1"


class _FakeTwilioClient:
    def __init__(self, sid="SM-e2e-1"):
        self.sid = sid
        self.send_calls: list[dict] = []

    def send_sms(self, *, to, from_, body):
        self.send_calls.append({"to": to, "from_": from_, "body": body})
        return self.sid


def test_end_to_end_replay_full_pipeline_is_idempotent(test_client, sqlite_session_factory, monkeypatch):
    """Posts a realistic signed-event sequence for one call — call_started,
    mid-call upsert_lead, mid-call book_slot, call_ended-with-transcript
    (which chains analysis -> HubSpot sync -> SMS) — TWICE in full, as a
    full webhook-delivery retry would actually arrive (every event
    re-delivered, not one event replayed on its own). Every idempotency
    guarantee must hold across the real call order: exactly one Call row,
    one HubSpot sync, one SMS send, no duplicate action_log/Lead/Appointment
    rows.
    """
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+15550000000")
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC-test")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("BOOKING_LINK_BASE_URL", "https://example.invalid/book")
    monkeypatch.setenv("HUBSPOT_ACCESS_TOKEN", "fake-hubspot-token")

    fake_openai = _FakeOpenAIClient(
        {
            "qualification_score": 0.9,
            "summary": "Caller Jane Doe needs an emergency plumbing repair and booked a slot.",
            "is_qualified_lead": True,
            "caller_name": "Jane Doe",
            "callback_number": "+15550100000",
            "service_requested": "plumbing repair",
            "urgency": "emergency",
            "appointment_booked": True,
        }
    )
    fake_hubspot = _FakeHubSpotClient()
    fake_twilio = _FakeTwilioClient()

    monkeypatch.setattr(post_call_analysis, "_get_client", lambda: fake_openai)
    monkeypatch.setattr(hubspot_sync, "HubSpotClient", lambda token: fake_hubspot)
    monkeypatch.setattr(sms_outbound, "_get_twilio_client", lambda: fake_twilio)

    call_id = "call-e2e-replay-1"
    # Monday, 2026-07-06, 10:00 local (America/Los_Angeles) — a valid
    # business-hours slot, same fixture date used by tests/test_sms_outbound.py.
    slot_start = "2026-07-06T10:00:00"

    def _deliver_sequence():
        # 1. call_started
        started_payload = json.dumps(
            {
                "event": "call_started",
                "call": {"call_id": call_id, "direction": "inbound", "start_timestamp": 1_700_000_000_000},
            }
        ).encode("utf-8")
        r1 = test_client.post(
            "/webhook/retell", content=started_payload, headers={"X-Retell-Signature": _retell_sign(started_payload)}
        )
        assert r1.status_code == 204

        # 2. mid-call upsert_lead tool call
        upsert_payload = json.dumps(
            {
                "name": "upsert_lead",
                "call": {"call_id": call_id},
                "args": {
                    "name": "Jane Doe",
                    "phone": "+15550100000",
                    "email": "jane@example.com",
                    "urgency": "emergency",
                },
            }
        ).encode("utf-8")
        r2 = test_client.post(
            "/tools/upsert-lead", content=upsert_payload, headers={"X-Retell-Signature": _retell_sign(upsert_payload)}
        )
        assert r2.status_code == 200

        # 3. mid-call book_slot tool call
        book_payload = json.dumps(
            {"name": "book_slot", "call": {"call_id": call_id}, "args": {"start_time": slot_start}}
        ).encode("utf-8")
        r3 = test_client.post(
            "/tools/book-slot", content=book_payload, headers={"X-Retell-Signature": _retell_sign(book_payload)}
        )
        assert r3.status_code == 200

        # 4. call_ended with transcript -> chains analysis + HubSpot + SMS
        ended_payload = json.dumps(
            {
                "event": "call_ended",
                "call": {
                    "call_id": call_id,
                    "end_timestamp": 1_700_000_060_000,
                    "transcript": "Caller: I have a burst pipe, need someone today.",
                },
            }
        ).encode("utf-8")
        r4 = test_client.post(
            "/webhook/retell", content=ended_payload, headers={"X-Retell-Signature": _retell_sign(ended_payload)}
        )
        assert r4.status_code == 204
        return r3.json()

    first_book_result = _deliver_sequence()
    second_book_result = _deliver_sequence()  # full webhook-delivery retry of every event, not just one

    assert first_book_result["booked"] is True
    assert second_book_result["booked"] is False  # re-delivery hits the same slot — correctly rejected, not duplicated
    assert second_book_result["reason"] == "slot_taken"

    # --- The actual idempotency assertions ---

    db = sqlite_session_factory()
    assert db.query(Call).filter(Call.retell_call_id == call_id).count() == 1
    assert db.query(Lead).filter(Lead.call_id.in_(db.query(Call.id).filter(Call.retell_call_id == call_id))).count() == 1
    assert db.query(Appointment).count() == 1

    assert len(fake_openai.chat.completions.create_calls) == 1  # LLM not re-run
    assert len(fake_hubspot.upsert_calls) == 1
    assert len(fake_hubspot.note_calls) == 1
    assert len(fake_twilio.send_calls) == 1

    for event_type in ("call_started", "call_ended"):
        assert (
            db.query(ActionLog)
            .filter(ActionLog.event_type == event_type, ActionLog.external_event_id == f"{call_id}:{event_type}")
            .count()
            == 1
        ), f"duplicate action_log row for {event_type}"

    call_row = db.query(Call).filter(Call.retell_call_id == call_id).one()
    assert db.query(ActionLog).filter(ActionLog.event_type == "hubspot_sync", ActionLog.call_id == call_row.id).count() == 1
    assert db.query(ActionLog).filter(ActionLog.event_type == "sms_outbound", ActionLog.call_id == call_row.id).count() == 1

    assert db.query(SmsMessage).filter(SmsMessage.call_id == call_row.id).count() == 1
    db.close()


# === Secondary finding: the summary/score/is_qualified_lead commit itself ===
# === previously wasn't actually covered by run_call_analysis's documented ===
# === "never raises... DB error... logged and swallowed" contract ===========


def test_failure_persisting_analysis_result_does_not_abort_hubspot_and_sms_chain(sqlite_session_factory, monkeypatch):
    """``run_call_analysis``'s own docstring claims a DB error is "logged and
    swallowed" for every step, including persisting ``summary``/
    ``qualification_score``/``is_qualified_lead`` — but that commit used to
    be the one step with no try/except around it at all, so a failure there
    would propagate out of the whole function uncaught, skipping the
    independent HubSpot/SMS chain entirely. Forces that commit to fail and
    confirms the chain still runs (gated on the in-memory ``analysis``
    object, not a re-read of the now-unpersisted columns)."""
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+15550000000")
    monkeypatch.setenv("BOOKING_LINK_BASE_URL", "https://example.invalid/book")

    db = sqlite_session_factory()
    call_row = Call(retell_call_id="call-persist-fail-1", status="ended", started_at=datetime.utcnow())
    db.add(call_row)
    db.commit()
    db.refresh(call_row)
    lead = Lead(call_id=call_row.id, name="Jane Doe", phone="+15550100000", email="jane@example.com")
    db.add(lead)
    db.commit()
    call_id = call_row.id
    db.close()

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
    fake_hubspot = _FakeHubSpotClient()
    fake_sms = _FakeTwilioClient(sid="SM-persist-fail-1")

    shared_db = sqlite_session_factory()
    original_commit = shared_db.commit
    commit_count = {"n": 0}

    def flaky_commit():
        commit_count["n"] += 1
        if commit_count["n"] == 1:  # the summary/score/is_qualified_lead persist commit
            raise RuntimeError("simulated transient DB error persisting analysis result")
        return original_commit()

    monkeypatch.setattr(shared_db, "commit", flaky_commit)

    post_call_analysis.run_call_analysis(
        call_id,
        "Caller: I have a burst pipe, need someone today.",
        client=fake_openai,
        session_factory=lambda: shared_db,
        hubspot_client=fake_hubspot,
        sms_client=fake_sms,
    )  # must not raise

    assert len(fake_hubspot.upsert_calls) == 1  # HubSpot sync still ran
    assert len(fake_sms.send_calls) == 1  # SMS still sent

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.id == call_id).one()
    assert call_row.summary is None  # the failed commit really didn't persist
    db.close()
