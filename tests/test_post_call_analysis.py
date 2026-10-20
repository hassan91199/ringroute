"""Tests for RR-6 post-call analysis: prompt building, persistence, and
idempotency against a replayed ``call_ended`` webhook delivery.

Uses a fake Anthropic client (no network, no API key needed) and an
in-memory SQLite DB shared across the webhook request and its background
task via SQLAlchemy's ``StaticPool`` — no external services at all, same
no-live-account discipline as RR-4/RR-5's own local verification.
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
import app.post_call_analysis as post_call_analysis
from app.db import get_db
from app.models import Base, Call

RETELL_API_KEY = "test-retell-key"


def _sign(raw_body: bytes, api_key: str, timestamp_ms: int | None = None) -> str:
    """Build an ``X-Retell-Signature`` header matching ``verify_signature``'s
    scheme in ``app/retell_webhook.py`` (HMAC-SHA256 of body + str(timestamp))."""
    timestamp_ms = timestamp_ms if timestamp_ms is not None else int(time.time() * 1000)
    digest = hmac.new(api_key.encode("utf-8"), digestmod=hashlib.sha256)
    digest.update(raw_body + str(timestamp_ms).encode("utf-8"))
    return f"v={timestamp_ms},d={digest.hexdigest()}"


class FakeToolUseBlock:
    type = "tool_use"

    def __init__(self, name, input):
        self.name = name
        self.input = input


class FakeMessage:
    def __init__(self, content, stop_reason="tool_use"):
        self.content = content
        self.stop_reason = stop_reason


class FakeMessages:
    """Stand-in for ``client.messages`` — records every ``create()`` call so
    tests can assert both the request shape and the call count."""

    def __init__(self, tool_input: dict):
        self.tool_input = tool_input
        self.create_calls: list[dict] = []

    def create(self, **kwargs):
        self.create_calls.append(kwargs)
        return FakeMessage([FakeToolUseBlock(post_call_analysis.ANALYSIS_TOOL_NAME, self.tool_input)])


class FakeClient:
    def __init__(self, tool_input: dict):
        self.messages = FakeMessages(tool_input)


TOOL_RESULT = {
    "qualification_score": 1.4,  # deliberately out-of-range, to exercise clamping
    "summary": "Caller Jane Doe needs an emergency plumbing repair and booked a slot.",
    "is_qualified_lead": True,
    "caller_name": "Jane Doe",
    "callback_number": "555-0100",
    "service_requested": "plumbing repair",
    "urgency": "emergency",
    "appointment_booked": True,
}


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
    monkeypatch.setattr(post_call_analysis, "SessionLocal", sqlite_session_factory)
    main.app.dependency_overrides[get_db] = override_get_db
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()


def _call_ended_payload(call_id: str, transcript: str) -> dict:
    return {
        "event": "call_ended",
        "call": {
            "call_id": call_id,
            "direction": "inbound",
            "start_timestamp": 1_700_000_000_000,
            "end_timestamp": 1_700_000_060_000,
            "transcript": transcript,
        },
    }


# --- Unit level: prompt building + result parsing, no DB/HTTP involved ----


def test_analyze_transcript_builds_prompt_and_parses_result():
    fake_client = FakeClient(TOOL_RESULT)
    transcript = "Caller: I have a burst pipe, need someone today."

    analysis = post_call_analysis.analyze_transcript(transcript, client=fake_client)

    # The request was built correctly: transcript in the prompt, the strict
    # tool declared, tool_choice left at auto (forcing it 400s on this model).
    assert len(fake_client.messages.create_calls) == 1
    call_kwargs = fake_client.messages.create_calls[0]
    assert call_kwargs["model"] == post_call_analysis.ANTHROPIC_MODEL
    assert transcript in call_kwargs["messages"][0]["content"]
    assert call_kwargs["tools"][0]["name"] == post_call_analysis.ANALYSIS_TOOL_NAME
    assert call_kwargs["tools"][0]["strict"] is True
    assert call_kwargs["tool_choice"] == {"type": "auto"}

    # The stubbed tool_use.input was correctly parsed and clamped.
    assert analysis.qualification_score == 1.0  # clamped from 1.4
    assert analysis.is_qualified_lead is True
    assert analysis.caller_name == "Jane Doe"
    assert analysis.callback_number == "555-0100"
    assert analysis.service_requested == "plumbing repair"
    assert analysis.urgency == "emergency"
    assert analysis.appointment_booked is True


def test_analyze_transcript_no_transcript_skips_llm_call():
    fake_client = FakeClient(TOOL_RESULT)
    analysis = post_call_analysis.analyze_transcript("   ", client=fake_client)
    assert fake_client.messages.create_calls == []  # no API call made at all
    assert analysis.qualification_score == 0.0
    assert analysis.is_qualified_lead is False


def test_run_call_analysis_persists_summary_and_score(sqlite_session_factory):
    db = sqlite_session_factory()
    call_row = Call(retell_call_id="call-1", status="ended", started_at=datetime.utcnow())
    db.add(call_row)
    db.commit()
    db.refresh(call_row)
    call_id = call_row.id
    db.close()

    fake_client = FakeClient(TOOL_RESULT)
    post_call_analysis.run_call_analysis(
        call_id,
        "Caller: I have a burst pipe, need someone today.",
        client=fake_client,
        session_factory=sqlite_session_factory,
    )

    db = sqlite_session_factory()
    refreshed = db.query(Call).filter(Call.id == call_id).one()
    assert refreshed.qualification_score == 1.0
    assert "Caller Jane Doe needs an emergency plumbing repair" in refreshed.summary
    assert "Lead: qualified" in refreshed.summary
    assert "Service: plumbing repair" in refreshed.summary
    assert "Urgency: emergency" in refreshed.summary
    assert "Appointment booked: yes" in refreshed.summary
    db.close()
    assert len(fake_client.messages.create_calls) == 1


# --- Webhook-level: the real trigger path + the idempotency guarantee ----


def test_webhook_call_ended_triggers_analysis_and_persists(test_client, sqlite_session_factory, monkeypatch):
    fake_client = FakeClient(TOOL_RESULT)
    monkeypatch.setattr(post_call_analysis, "_get_client", lambda: fake_client)

    payload = _call_ended_payload("call-abc", "Caller: I have a burst pipe, need someone today.")
    raw_body = json.dumps(payload).encode("utf-8")
    headers = {"X-Retell-Signature": _sign(raw_body, RETELL_API_KEY)}

    response = test_client.post("/webhook/retell", content=raw_body, headers=headers)
    assert response.status_code == 204
    assert len(fake_client.messages.create_calls) == 1

    db = sqlite_session_factory()
    call_row = db.query(Call).filter(Call.retell_call_id == "call-abc").one()
    assert call_row.qualification_score == 1.0
    assert "Caller Jane Doe needs an emergency plumbing repair" in call_row.summary
    db.close()


def test_webhook_replay_does_not_call_llm_twice(test_client, monkeypatch):
    fake_client = FakeClient(TOOL_RESULT)
    monkeypatch.setattr(post_call_analysis, "_get_client", lambda: fake_client)

    payload = _call_ended_payload("call-replay", "Caller: I have a burst pipe, need someone today.")
    raw_body = json.dumps(payload).encode("utf-8")
    headers = {"X-Retell-Signature": _sign(raw_body, RETELL_API_KEY)}

    first = test_client.post("/webhook/retell", content=raw_body, headers=headers)
    second = test_client.post("/webhook/retell", content=raw_body, headers=headers)

    assert first.status_code == 204
    assert second.status_code == 204  # duplicate delivery — still acknowledged
    assert len(fake_client.messages.create_calls) == 1  # NOT called a second time
