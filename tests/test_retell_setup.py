"""Tests for scripts/retell_setup.py against a fake Retell API (no network, no key)."""

import json

import httpx
import pytest

from scripts import retell_setup

HOST = "https://demo.example.ngrok-free.app"


class FakeRetell:
    def __init__(self, fail_on: str | None = None):
        self.requests: list[tuple[str, str, dict]] = []
        self.fail_on = fail_on

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        path = request.url.path
        self.requests.append((request.method, path, body))
        if self.fail_on and path.startswith(self.fail_on):
            return httpx.Response(400, json={"error": "bad"})
        if path == "/create-conversation-flow":
            return httpx.Response(201, json={"conversation_flow_id": "cf_1", "version": 0})
        if path == "/create-agent":
            return httpx.Response(201, json={"agent_id": "ag_1", "version": 0})
        return httpx.Response(200, json={})


def _client(fake):
    return httpx.Client(base_url="https://api.retellai.com", transport=httpx.MockTransport(fake))


def _run(fake, state, phone=None):
    return retell_setup.setup(_client(fake), host=HOST, business_name="Acme Plumbing",
                              business_type="plumber", phone_number=phone, state=state)


def test_first_run_creates_flow_then_agent_and_binds_number():
    fake = FakeRetell()
    state = _run(fake, {}, phone="+14155550123")

    assert [(m, p) for m, p, _ in fake.requests] == [
        ("POST", "/create-conversation-flow"),
        ("POST", "/create-agent"),
        ("PATCH", "/update-phone-number/+14155550123"),
    ]
    flow_body, agent_body, phone_body = (b for _, _, b in fake.requests)
    assert retell_setup.PLACEHOLDER not in json.dumps(flow_body)
    assert retell_setup.PLACEHOLDER not in json.dumps(agent_body)
    assert {t["url"] for t in flow_body["tools"]} == {
        f"{HOST}/tools/{n}" for n in ("check-availability", "upsert-lead", "book-slot", "escalate")
    }
    assert flow_body["default_dynamic_variables"]["business_name"] == "Acme Plumbing"
    assert agent_body["webhook_url"] == f"{HOST}/webhook/retell"
    assert agent_body["response_engine"] == {"type": "conversation-flow", "conversation_flow_id": "cf_1"}
    assert "Acme Plumbing" in agent_body["voicemail_option"]["action"]["text"]
    assert phone_body == {"inbound_agents": [{"agent_id": "ag_1", "weight": 1}]}
    assert state == {"conversation_flow_id": "cf_1", "agent_id": "ag_1", "host": HOST,
                     "phone_number": "+14155550123"}


def test_rerun_creates_new_flow_and_repoints_existing_agent():
    fake = FakeRetell()
    _run(fake, {"conversation_flow_id": "cf_old", "agent_id": "ag_1"})
    assert [(m, p) for m, p, _ in fake.requests] == [
        ("POST", "/create-conversation-flow"),
        ("PATCH", "/update-agent/ag_1"),
    ]
    assert fake.requests[1][2]["response_engine"]["conversation_flow_id"] == "cf_1"


def test_agent_failure_keeps_created_flow_id_in_state():
    fake = FakeRetell(fail_on="/create-agent")
    state: dict = {}
    with pytest.raises(SystemExit):
        _run(fake, state)
    assert state == {"conversation_flow_id": "cf_1"}


def test_source_files_are_not_modified():
    before = (retell_setup.RETELL_DIR / "conversation_flow.json").read_text()
    _run(FakeRetell(), {})
    assert (retell_setup.RETELL_DIR / "conversation_flow.json").read_text() == before
