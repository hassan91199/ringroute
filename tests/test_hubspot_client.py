"""Tests for HubSpotClient.upsert_contact's request shapes against a fake HubSpot API."""

import json

import httpx

from app.hubspot_client import HubSpotClient


def _client(handler):
    http = httpx.Client(base_url="https://api.hubapi.com", transport=httpx.MockTransport(handler))
    return HubSpotClient("token", http=http)


def _recorder(responses):
    seen = []

    def handler(request):
        body = json.loads(request.content) if request.content else None
        seen.append((request.method, request.url.path, body))
        return responses[(request.method, request.url.path)]

    return seen, handler


def test_email_uses_batch_upsert_keyed_on_email():
    seen, handler = _recorder({
        ("POST", "/crm/v3/objects/contacts/batch/upsert"): httpx.Response(200, json={"results": [{"id": "c1"}]}),
    })
    assert _client(handler).upsert_contact(email="a@example.com", phone="+1555", name="Ann Lee") == "c1"
    (_, _, body), = seen
    assert body["inputs"][0]["idProperty"] == "email"
    assert body["inputs"][0]["properties"] == {"email": "a@example.com", "phone": "+1555",
                                               "firstname": "Ann", "lastname": "Lee"}


def test_phone_only_creates_contact_when_search_finds_none():
    seen, handler = _recorder({
        ("POST", "/crm/v3/objects/contacts/search"): httpx.Response(200, json={"results": []}),
        ("POST", "/crm/v3/objects/contacts"): httpx.Response(201, json={"id": "c2"}),
    })
    assert _client(handler).upsert_contact(email=None, phone="+923001234567", name="John Carter") == "c2"
    assert [(m, p) for m, p, _ in seen] == [
        ("POST", "/crm/v3/objects/contacts/search"),
        ("POST", "/crm/v3/objects/contacts"),
    ]
    assert seen[0][2]["filterGroups"][0]["filters"][0] == {
        "propertyName": "phone", "operator": "EQ", "value": "+923001234567"}
    assert seen[1][2] == {"properties": {"phone": "+923001234567", "firstname": "John", "lastname": "Carter"}}


def test_phone_only_updates_existing_contact_instead_of_duplicating():
    seen, handler = _recorder({
        ("POST", "/crm/v3/objects/contacts/search"): httpx.Response(200, json={"results": [{"id": "c3"}]}),
        ("PATCH", "/crm/v3/objects/contacts/c3"): httpx.Response(200, json={"id": "c3"}),
    })
    assert _client(handler).upsert_contact(email=None, phone="+923001234567", name="John") == "c3"
    assert [(m, p) for m, p, _ in seen][1] == ("PATCH", "/crm/v3/objects/contacts/c3")
