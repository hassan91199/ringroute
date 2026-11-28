"""Tests for scripts/twilio_setup.py against a fake Twilio API (no network)."""

from urllib.parse import parse_qs

import httpx
import pytest

from scripts import twilio_setup


def _client(handler):
    return httpx.Client(base_url="https://api.twilio.com", transport=httpx.MockTransport(handler))


def test_sets_sms_url_on_the_matching_number():
    seen = []

    def handler(request):
        seen.append(request)
        if request.method == "GET":
            assert request.url.params["PhoneNumber"] == "+15550001111"
            return httpx.Response(200, json={"incoming_phone_numbers": [{"sid": "PN123"}]})
        return httpx.Response(200, json={})

    url = twilio_setup.configure_sms_webhook(
        _client(handler), account_sid="AC1", number="+15550001111", host="https://x.trycloudflare.com"
    )
    assert url == "https://x.trycloudflare.com/webhook/twilio-sms"
    post = seen[1]
    assert post.url.path == "/2010-04-01/Accounts/AC1/IncomingPhoneNumbers/PN123.json"
    assert parse_qs(post.content.decode()) == {"SmsUrl": [url], "SmsMethod": ["POST"]}


def test_unknown_number_fails_clearly():
    def handler(request):
        return httpx.Response(200, json={"incoming_phone_numbers": []})

    with pytest.raises(SystemExit, match="not a number on this Twilio account"):
        twilio_setup.configure_sms_webhook(_client(handler), account_sid="AC1", number="+1555", host="https://x")
