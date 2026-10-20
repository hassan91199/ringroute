"""Retell AI webhook signature verification.

Implements Retell's documented signature scheme so we can verify webhooks
without taking a dependency on the Retell SDK. Docs consulted (fetched live,
not from training-data memory):

- https://docs.retellai.com/features/webhook
  General webhook behavior: event types (``call_started``, ``call_ended``,
  ``call_analyzed``, plus transcript/transfer events), payload shape
  (``{"event": ..., "call": {...}}``), and that Retell expects a bare 2xx
  response and retries up to 3 times on anything else (so handling must be
  idempotent).
- https://docs.retellai.com/features/secure-webhook
  The "verify without the SDK" page: header name, HMAC construction, and
  timestamp tolerance.
- https://github.com/RetellAI/retell-python-sdk, ``src/retell/lib/webhook_auth.py``
  Cross-checked the docs against the actual SDK source (ground truth for the
  byte-for-byte construction), since the hosted docs don't show the raw
  algorithm inline. The SDK's ``symmetric`` verifier is exactly what's
  reimplemented below.

Scheme:

- Header: ``X-Retell-Signature``, formatted as ``v=<unix_ms_timestamp>,d=<hex_digest>``.
- Digest: ``HMAC-SHA256(raw_body + str(timestamp), key=<Retell API key>)``,
  hex-encoded. Note the timestamp is appended to the *raw* request body
  bytes with no separator before hashing — not hashed on its own, and not
  re-serialized JSON (re-serializing can change whitespace/key order and
  break verification).
- Freshness: reject if the timestamp is more than 5 minutes from now, to
  stop replay of an old, otherwise-valid signature.
- Comparison: constant-time (``hmac.compare_digest``).
"""

import hashlib
import hmac
import re
import time

SIGNATURE_HEADER = "x-retell-signature"

_SIGNATURE_RE = re.compile(r"v=(\d+),d=([0-9a-f]{64})")

DEFAULT_TOLERANCE_MS = 5 * 60 * 1000  # 5 minutes, matching Retell's own window


def verify_signature(
    raw_body: bytes,
    signature_header: str | None,
    api_key: str | None,
    *,
    tolerance_ms: int = DEFAULT_TOLERANCE_MS,
    now_ms: int | None = None,
) -> bool:
    """Return True iff ``signature_header`` is a valid, fresh Retell signature for ``raw_body``.

    ``api_key`` is the Retell API key with the webhook badge (``RETELL_API_KEY``).
    """
    if not signature_header or not api_key:
        return False

    match = _SIGNATURE_RE.fullmatch(signature_header.strip())
    if not match:
        return False

    timestamp_str, digest = match.group(1), match.group(2)
    timestamp = int(timestamp_str)
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    if abs(now_ms - timestamp) > tolerance_ms:
        return False

    expected = hmac.new(api_key.encode("utf-8"), digestmod=hashlib.sha256)
    expected.update(raw_body + timestamp_str.encode("utf-8"))
    return hmac.compare_digest(expected.hexdigest(), digest)
