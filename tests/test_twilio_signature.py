"""Unit tests for RR-8's Twilio ``X-Twilio-Signature`` verification
(``app/twilio_signature.py``): a correctly-signed request validates, and a
tampered/wrong-token/missing signature is rejected.
"""

import base64
import hashlib
import hmac

from app.twilio_signature import verify_twilio_signature

AUTH_TOKEN = "test-twilio-auth-token"


def _sign(url: str, params: dict, auth_token: str = AUTH_TOKEN) -> str:
    """Independent reimplementation of the twilio-python SDK's
    ``compute_signature`` (URL + sorted param name+value, no separators,
    HMAC-SHA1, base64) — kept deliberately separate from
    ``app.twilio_signature``'s own internals so this test doesn't just
    check the implementation against itself.
    """
    string_to_sign = url
    for key in sorted(params.keys()):
        string_to_sign += key + str(params[key])
    digest = hmac.new(auth_token.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("utf-8")


def test_valid_signature_verifies():
    url = "https://ringroute.example/webhook/twilio-sms"
    params = {"From": "+15550100000", "To": "+15559999999", "Body": "yes", "MessageSid": "SM123"}
    signature = _sign(url, params)

    assert verify_twilio_signature(url, params, signature, AUTH_TOKEN) is True


def test_tampered_body_param_rejected():
    url = "https://ringroute.example/webhook/twilio-sms"
    params = {"From": "+15550100000", "To": "+15559999999", "Body": "yes", "MessageSid": "SM123"}
    signature = _sign(url, params)

    tampered_params = dict(params, Body="no")  # attacker flips the reply after signing
    assert verify_twilio_signature(url, tampered_params, signature, AUTH_TOKEN) is False


def test_wrong_auth_token_rejected():
    url = "https://ringroute.example/webhook/twilio-sms"
    params = {"From": "+15550100000", "To": "+15559999999", "Body": "yes", "MessageSid": "SM123"}
    signature = _sign(url, params, auth_token="a-different-token")

    assert verify_twilio_signature(url, params, signature, AUTH_TOKEN) is False


def test_missing_signature_rejected():
    url = "https://ringroute.example/webhook/twilio-sms"
    params = {"From": "+15550100000", "To": "+15559999999", "Body": "yes", "MessageSid": "SM123"}

    assert verify_twilio_signature(url, params, None, AUTH_TOKEN) is False


def test_missing_auth_token_rejected():
    url = "https://ringroute.example/webhook/twilio-sms"
    params = {"From": "+15550100000", "To": "+15559999999", "Body": "yes", "MessageSid": "SM123"}
    signature = _sign(url, params)

    assert verify_twilio_signature(url, params, signature, None) is False
