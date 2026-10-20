"""Twilio inbound-webhook (``X-Twilio-Signature``) verification (RR-8).

A different mechanism from Retell's (``app/retell_webhook.py``'s
``v=<ts>,d=<hex hmac-sha256>`` over the raw body) — same discipline as that
module, this was confirmed against Twilio's docs (and, since the docs page
itself left the exact byte-level construction underspecified, cross-checked
against the ``twilio-python`` SDK's own reference implementation, the same
"docs first, SDK source for the exact bytes" approach RR-4 used for Retell).

Docs/source consulted live this session (not from training-data memory):

- https://www.twilio.com/docs/usage/webhooks/webhooks-security
  States the header name (``X-Twilio-Signature``), the algorithm
  (HMAC-SHA1, keyed with the account Auth Token), and the two inputs: (1)
  the exact webhook URL Twilio called, including its query string, used
  byte-for-byte with no decode/re-encode; (2) for a form-encoded
  (``application/x-www-form-urlencoded``) request — which, per
  ``app/twilio_signature.py``'s sibling module's research, inbound SMS
  webhooks always are — every POST parameter, sorted alphabetically by
  name and appended to the URL. It does *not* state the output encoding or
  the exact concatenation format (no separator vs. ``name=value&...``) —
  those came from the SDK source below.
- https://github.com/twilio/twilio-python, ``twilio/request_validator.py``
  (``compute_signature``/``validate``): the ground truth for the exact
  bytes. Confirmed from source: the string-to-sign is the URL followed by,
  for each POST param name in sorted order (case-sensitive, Python
  string-sort), the name immediately followed by its value — **no**
  separator at all between or within pairs (not ``&``, not ``=``). The
  HMAC-SHA1 digest of that string (UTF-8 encoded, key = Auth Token, also
  UTF-8) is base64-encoded; that's what's compared (constant-time) against
  the header. The SDK also tries the URL with its default port added and
  removed (``https`` implies 443, otherwise 80) and accepts either match —
  reimplemented here as ``url`` and ``url`` with an explicit default port
  appended, in case Twilio's URL reconstruction behind a proxy includes or
  omits the port inconsistently with what this app sees. A JSON-body
  variant (``bodySHA256`` query param) exists in the SDK but is irrelevant
  here since Twilio's inbound SMS webhook is always form-encoded, not JSON.

## The URL Twilio actually signs over

Twilio signs the *exact* URL it called — including scheme and host — not
just the path. Behind a reverse proxy/tunnel, what this app sees as
``request.url`` can differ from what Twilio actually dialed (e.g. a
different scheme or a stripped port). This repo has no live deploy to
observe that against, so ``app/main.py`` builds the URL to verify against
from the live request by default, with an optional ``PUBLIC_BASE_URL``
env var to override the scheme+host if a real deployment ever needs it
(documented in ``.env.example``). This is a known, called-out limitation,
not a verified-working proxy setup.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from urllib.parse import urlsplit, urlunsplit


def _compute_signature(url: str, params: dict[str, str], auth_token: str) -> str:
    string_to_sign = url
    for key in sorted(params.keys()):
        string_to_sign += key + str(params[key])
    digest = hmac.new(auth_token.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("utf-8")


def _with_explicit_default_port(url: str) -> str:
    """Return ``url`` with its scheme's default port made explicit (443 for
    https, 80 otherwise), mirroring the twilio-python SDK's add_port/
    remove_port pair so either form of a URL Twilio might have seen still
    verifies."""
    parts = urlsplit(url)
    if ":" in (parts.netloc.split("@")[-1] or ""):
        return url  # port already explicit
    default_port = 443 if parts.scheme == "https" else 80
    netloc = f"{parts.netloc}:{default_port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def verify_twilio_signature(
    url: str,
    params: dict[str, str],
    signature_header: str | None,
    auth_token: str | None,
) -> bool:
    """Return True iff ``signature_header`` is a valid Twilio signature for a
    form-encoded POST of ``params`` to ``url``.

    ``params`` should be every POST parameter Twilio sent (e.g. From, To,
    Body, MessageSid, AccountSid, ...) — Twilio's own docs warn new ones can
    appear without notice, so callers should pass the full parsed form body,
    not a hand-picked subset. Each key is assumed single-valued (true for
    every field Twilio's inbound SMS payload sends, including the numbered
    ``MediaUrlN`` fields, which are already unique keys) — repeated values
    for the same key are not specially deduplicated/sorted the way the
    twilio-python SDK's ``get_values`` does, which is a documented
    simplification, not an oversight.
    """
    if not signature_header or not auth_token or not url:
        return False

    candidates = {url, _with_explicit_default_port(url)}
    for candidate_url in candidates:
        expected = _compute_signature(candidate_url, params, auth_token)
        if hmac.compare_digest(expected, signature_header):
            return True
    return False
