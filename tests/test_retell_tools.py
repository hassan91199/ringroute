"""Tests for RR-9's ``/tools/escalate`` mid-call tool: the in-progress
``Call`` row gets ``escalated``/``escalation_reason`` recorded, exactly one
heads-up SMS goes to ``OWNER_PHONE_NUMBER`` (reusing ``app.twilio_client``,
no live Twilio account needed), and a repeated tool call for the same
``call_id`` does not send a second owner alert.

Drives the real ``/tools/escalate`` FastAPI route with Starlette's
``TestClient``, same approach as ``tests/test_post_call_analysis.py``'s
Retell webhook tests. In-memory SQLite, same no-live-account discipline as
every other integration test in this repo.
"""

import hashlib
import hmac
import json
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.main as main
import app.retell_tools as retell_tools
from app.db import get_db
from app.models import ActionLog, Base, Call, Lead

RETELL_API_KEY = "test-retell-key"
OWNER_PHONE_NUMBER = "+15559998888"
TWILIO_FROM_NUMBER = "+15550000000"


def _sign(raw_body: bytes, api_key: str = RETELL_API_KEY, timestamp_ms: int | None = None) -> str:
    """Build an ``X-Retell-Signature`` header matching ``verify_signature``'s
    scheme in ``app/retell_webhook.py`` (HMAC-SHA256 of body + str(timestamp))."""
    timestamp_ms = timestamp_ms if timestamp_ms is not None else int(time.time() * 1000)
    digest = hmac.new(api_key.encode("utf-8"), digestmod=hashlib.sha256)
    digest.update(raw_body + str(timestamp_ms).encode("utf-8"))
    return f"v={timestamp_ms},d={digest.hexdigest()}"


class FakeTwilioClient:
    """Stand-in for ``TwilioClient`` — records every call so tests can
    assert both the request shape and the call count."""

    def __init__(self, sid: str = "SM-owner-1"):
        self.sid = sid
        self.send_calls: list[dict] = []

    def send_sms(self, *, to, from_, body):
        self.send_calls.append({"to": to, "from_": from_, "body": body})
        return self.sid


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

    monkeypatch.setenv("RETELL_API_KEY", RETELL_API_KEY)
    monkeypatch.setenv("OWNER_PHONE_NUMBER", OWNER_PHONE_NUMBER)
    monkeypatch.setenv("TWILIO_FROM_NUMBER", TWILIO_FROM_NUMBER)
    main.app.dependency_overrides[get_db] = override_get_db
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()


def _escalate_payload(call_id: str, reason: str = "Caller is upset about a past service issue.") -> bytes:
    return json.dumps({"name": "escalate_to_human", "call": {"call_id": call_id}, "args": {"reason": reason}}).encode(
        "utf-8"
    )


def _make_lead(session_factory, *, call_id="call-escalate-1", name="Jane Doe", phone="+15550100000"):
    db = session_factory()
    call_row = Call(retell_call_id=call_id, status="in_progress", started_at=datetime.utcnow())
    db.add(call_row)
    db.commit()
    db.refresh(call_row)
    lead = Lead(call_id=call_row.id, name=name, phone=phone)
    db.add(lead)
    db.commit()
    db.close()


# --- 1. A valid escalation call records the Call row and sends one owner SMS ---


def test_escalation_records_call_fields_and_sends_owner_sms(test_client, sqlite_session_factory, monkeypatch):
    fake_twilio = FakeTwilioClient()
    monkeypatch.setattr(retell_tools, "_get_twilio_client", lambda: fake_twilio)

    _make_lead(sqlite_session_factory, call_id="call-escalate-1", name="Jane Doe", phone="+15550100000")

    raw_body = _escalate_payload("call-escalate-1", reason="Caller asked for a human, upset about billing.")
    response = test_client.post(
        "/tools/escalate", content=raw_body, headers={"X-Retell-Signature": _sign(raw_body)}
    )

    assert response.status_code == 200
    data = response.json()
    assert data["escalated"] is True
    assert data["owner_notified"] is True

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.retell_call_id == "call-escalate-1").one()
    assert call_row.escalated is True
    assert "upset about billing" in call_row.escalation_reason
    db.close()

    assert len(fake_twilio.send_calls) == 1
    sent = fake_twilio.send_calls[0]
    assert sent["to"] == OWNER_PHONE_NUMBER
    assert sent["from_"] == TWILIO_FROM_NUMBER
    assert "Jane Doe" in sent["body"]
    assert "+15550100000" in sent["body"]
    assert "upset about billing" in sent["body"]


# --- 2. No Lead on file yet still escalates + notifies, without crashing ---


def test_escalation_with_no_lead_on_file_still_notifies(test_client, monkeypatch):
    fake_twilio = FakeTwilioClient()
    monkeypatch.setattr(retell_tools, "_get_twilio_client", lambda: fake_twilio)

    raw_body = _escalate_payload("call-no-lead-1", reason="Ambiguous request, no matching flow step.")
    response = test_client.post(
        "/tools/escalate", content=raw_body, headers={"X-Retell-Signature": _sign(raw_body)}
    )

    assert response.status_code == 200
    assert response.json()["owner_notified"] is True
    assert len(fake_twilio.send_calls) == 1
    assert "no lead details on file" in fake_twilio.send_calls[0]["body"]


# --- 3. A repeated escalation tool call for the same call_id sends only one owner alert ---


def test_repeated_escalation_for_same_call_sends_only_one_sms(test_client, sqlite_session_factory, monkeypatch):
    fake_twilio = FakeTwilioClient()
    monkeypatch.setattr(retell_tools, "_get_twilio_client", lambda: fake_twilio)

    raw_body_1 = _escalate_payload("call-dup-1", reason="Caller upset.")
    raw_body_2 = _escalate_payload("call-dup-1", reason="Still upset, asked again for a human.")

    first = test_client.post("/tools/escalate", content=raw_body_1, headers={"X-Retell-Signature": _sign(raw_body_1)})
    second = test_client.post(
        "/tools/escalate", content=raw_body_2, headers={"X-Retell-Signature": _sign(raw_body_2)}
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["owner_notified"] is True
    assert second.json()["owner_notified"] is False  # not sent a second time

    assert len(fake_twilio.send_calls) == 1  # NOT sent twice

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.retell_call_id == "call-dup-1").one()
    assert call_row.escalated is True
    # The DB field write itself isn't gated — it reflects the latest reason —
    # only the SMS send is deduped.
    assert call_row.escalation_reason == "Still upset, asked again for a human."
    assert db.query(ActionLog).filter(ActionLog.event_type == "escalation_sms").count() == 1
    db.close()


# --- 4. An invalid signature is rejected, no DB row and no SMS ---


def test_escalation_invalid_signature_rejected(test_client, sqlite_session_factory, monkeypatch):
    fake_twilio = FakeTwilioClient()
    monkeypatch.setattr(retell_tools, "_get_twilio_client", lambda: fake_twilio)

    raw_body = _escalate_payload("call-bad-sig-1")
    response = test_client.post(
        "/tools/escalate", content=raw_body, headers={"X-Retell-Signature": "v=1,d=" + "0" * 64}
    )

    assert response.status_code == 401
    assert fake_twilio.send_calls == []
    db = sqlite_session_factory()
    assert db.query(Call).filter(Call.retell_call_id == "call-bad-sig-1").count() == 0
    db.close()


# --- 5. Owner notification not configured: still escalates, no SMS, no crash ---


def test_escalation_without_owner_phone_configured_still_records(test_client, sqlite_session_factory, monkeypatch):
    fake_twilio = FakeTwilioClient()
    monkeypatch.setattr(retell_tools, "_get_twilio_client", lambda: fake_twilio)
    monkeypatch.delenv("OWNER_PHONE_NUMBER", raising=False)

    raw_body = _escalate_payload("call-no-owner-1")
    response = test_client.post(
        "/tools/escalate", content=raw_body, headers={"X-Retell-Signature": _sign(raw_body)}
    )

    assert response.status_code == 200
    assert response.json()["owner_notified"] is False
    assert fake_twilio.send_calls == []

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.retell_call_id == "call-no-owner-1").one()
    assert call_row.escalated is True
    db.close()


# --- upsert-lead: caller-ID fallback when the caller gives no usable number ---


def _post_upsert(test_client, *, call_id, args, from_number=None):
    call = {"call_id": call_id}
    if from_number is not None:
        call["from_number"] = from_number
    raw = json.dumps({"name": "upsert_lead", "call": call, "args": args}).encode("utf-8")
    return test_client.post(
        "/tools/upsert-lead",
        content=raw,
        headers={"content-type": "application/json", "x-retell-signature": _sign(raw)},
    )


def test_upsert_lead_uses_caller_id_when_phone_is_not_a_number(test_client):
    resp = _post_upsert(
        test_client,
        call_id="call-phone-1",
        args={"name": "John", "phone": "the one I'm calling you from"},
        from_number="+14155550123",
    )
    assert resp.status_code == 200
    assert resp.json()["phone"] == "+14155550123"


def test_upsert_lead_keeps_a_real_phone_over_caller_id(test_client):
    resp = _post_upsert(
        test_client,
        call_id="call-phone-2",
        args={"name": "John", "phone": "(415) 555-0199"},
        from_number="+14155550123",
    )
    assert resp.json()["phone"] == "(415) 555-0199"


def test_upsert_lead_does_not_overwrite_real_phone_with_caller_id_later(test_client):
    _post_upsert(test_client, call_id="call-phone-3", args={"phone": "+14155550199"}, from_number="+14155550123")
    resp = _post_upsert(test_client, call_id="call-phone-3", args={"email": "j@example.com"}, from_number="+14155550123")
    assert resp.json()["phone"] == "+14155550199"


def test_upsert_lead_leaves_phone_empty_without_caller_id(test_client):
    resp = _post_upsert(test_client, call_id="call-phone-4", args={"name": "John", "phone": "this one"})
    assert resp.json()["phone"] is None
