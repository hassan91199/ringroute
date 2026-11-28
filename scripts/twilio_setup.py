"""Point the Twilio number's incoming-SMS webhook at this app.

Looks up ``TWILIO_FROM_NUMBER`` on the Twilio account and sets its SMS URL to
``<host>/webhook/twilio-sms`` (POST), so caller replies reach
``app/sms_inbound.py``. Rerun whenever the tunnel URL changes.

The app must also have ``PUBLIC_BASE_URL`` set to the same host: Twilio signs
the public URL it called, which differs from what the app sees behind a
tunnel (see ``app/main.py``'s ``_twilio_webhook_url``).

Needs ``TWILIO_ACCOUNT_SID``, ``TWILIO_AUTH_TOKEN`` and ``TWILIO_FROM_NUMBER``
in the environment or ``.env``.

Usage::

    python -m scripts.twilio_setup --host https://abc123.trycloudflare.com
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent


def configure_sms_webhook(client: httpx.Client, *, account_sid: str, number: str, host: str) -> str:
    """Set the number's SmsUrl. Returns the URL that was set."""
    base = f"/2010-04-01/Accounts/{account_sid}/IncomingPhoneNumbers"
    resp = client.get(f"{base}.json", params={"PhoneNumber": number})
    if resp.status_code >= 400:
        raise SystemExit(f"Twilio number lookup failed ({resp.status_code}): {resp.text}")
    matches = resp.json().get("incoming_phone_numbers", [])
    if not matches:
        raise SystemExit(f"{number} is not a number on this Twilio account")

    sms_url = f"{host}/webhook/twilio-sms"
    resp = client.post(f"{base}/{matches[0]['sid']}.json", data={"SmsUrl": sms_url, "SmsMethod": "POST"})
    if resp.status_code >= 400:
        raise SystemExit(f"Twilio number update failed ({resp.status_code}): {resp.text}")
    return sms_url


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", required=True, help="Public base URL of the app")
    args = parser.parse_args(argv)
    host = args.host.rstrip("/")
    if not host.startswith("https://"):
        sys.exit("--host must be an https:// URL that Twilio can reach")

    load_dotenv(REPO_ROOT / ".env")
    sid = os.environ.get("TWILIO_ACCOUNT_SID")
    token = os.environ.get("TWILIO_AUTH_TOKEN")
    number = os.environ.get("TWILIO_FROM_NUMBER")
    if not (sid and token and number):
        sys.exit("TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_FROM_NUMBER must be set in .env")

    with httpx.Client(base_url="https://api.twilio.com", auth=(sid, token), timeout=30) as client:
        sms_url = configure_sms_webhook(client, account_sid=sid, number=number, host=host)
    print(f"Incoming SMS on {number} now goes to {sms_url}")
    if os.environ.get("PUBLIC_BASE_URL", "").rstrip("/") != host:
        print(f"Reminder: set PUBLIC_BASE_URL={host} in .env and restart the app")


if __name__ == "__main__":
    main()
