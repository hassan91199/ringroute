"""Thin Twilio REST API client (RR-8): sending one outbound SMS.

Docs consulted live this session (not from training-data memory):

- https://www.twilio.com/docs/sms/api/message-resource
  ``POST https://api.twilio.com/2010-04-01/Accounts/{AccountSid}/Messages.json``
  is the Messages resource's create endpoint. Request body is
  ``application/x-www-form-urlencoded``. ``To`` is the only strictly
  required parameter; a sender (``From`` or ``MessagingServiceSid``) and a
  content field (``Body``/``MediaUrl``/``ContentSid``) are each "one of
  these" requirements — this client always sends ``From`` + ``Body``, the
  simple case this demo needs. The JSON response's ``sid`` field (prefixed
  ``SM`` for an SMS) is the message id persisted into
  ``sms_messages.twilio_message_sid``; ``status``/``error_code``/
  ``error_message`` are also available on the response but not currently
  used past raising on a non-2xx. The docs' own curl sample authenticates
  with HTTP Basic auth (``-u``); the page's fetch sample uses the Account
  SID + Auth Token form of that same Basic-auth pattern (API keys are its
  *recommended* production credential, but Account SID + Auth Token is the
  pair this repo's ``.env.example`` already follows the convention of using
  for the other provider, HubSpot's bearer token aside) — so
  ``TWILIO_ACCOUNT_SID``/``TWILIO_AUTH_TOKEN`` are used directly as the
  Basic-auth username/password here.

No live Twilio account is available to exercise this against — same
no-live-account discipline as ``app/hubspot_client.py``. ``TwilioClient``
takes an injectable ``http`` object (anything exposing
``.post(path, data=..., auth=...) -> response`` with
``.status_code``/``.json()``/``.text``) so tests can verify the exact
request shape without a real account or network call.
"""

from __future__ import annotations

API_BASE = "https://api.twilio.com/2010-04-01"


class TwilioError(RuntimeError):
    """Raised when Twilio's API returns a non-2xx response."""


class TwilioClient:
    """Basic-auth (Account SID / Auth Token) Twilio client for sending SMS.

    Real usage constructs this with an ``httpx``-style HTTP client; tests
    pass a stub recording calls instead (see ``tests/test_sms_outbound.py``).
    """

    def __init__(self, account_sid: str, auth_token: str, *, http=None):
        self._account_sid = account_sid
        self._auth_token = auth_token
        self._http = http or self._default_http()

    def _default_http(self):
        import httpx

        return httpx.Client(base_url=API_BASE, timeout=10.0)

    def send_sms(self, *, to: str, from_: str, body: str) -> str:
        """Send one SMS. Returns Twilio's message sid.

        Raises ``TwilioError`` on a non-2xx response.
        """
        path = f"/Accounts/{self._account_sid}/Messages.json"
        response = self._http.post(
            path,
            data={"To": to, "From": from_, "Body": body},
            auth=(self._account_sid, self._auth_token),
        )
        if response.status_code >= 300:
            raise TwilioError(f"Twilio {path} failed: {response.status_code} {response.text}")
        return response.json()["sid"]
