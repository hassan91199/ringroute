"""Shared ``calls`` row lookup helper.

Both the async post-call webhook (``app/retell_webhook.py`` / ``app/main.py``,
RR-4) and the synchronous mid-call tool endpoints (``app/retell_tools.py``,
RR-5) need to find-or-create the ``calls`` row for a given Retell
``call_id``. A mid-call tool request can arrive before the ``call_started``
webhook has been processed — they're delivered over independent channels
with no ordering guarantee — so both call sites need the same
tolerant "create a bare row if one doesn't exist yet" behavior. This module
is that one shared implementation instead of two copies drifting apart.
"""

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models import Call


def ms_to_datetime(ms) -> datetime | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def get_or_create_call(
    db: Session,
    *,
    retell_call_id: str,
    direction: str | None = None,
    start_timestamp_ms=None,
) -> Call:
    """Find the ``Call`` row for ``retell_call_id``, creating a bare one if needed.

    Safe to call on every request (including replays/duplicate tool calls):
    it only inserts when no row exists yet for ``retell_call_id``.
    """
    call_row = db.query(Call).filter(Call.retell_call_id == retell_call_id).one_or_none()
    if call_row is None:
        call_row = Call(
            retell_call_id=retell_call_id,
            direction=direction or "inbound",
            status="registered",
            started_at=ms_to_datetime(start_timestamp_ms) or datetime.utcnow(),
        )
        db.add(call_row)
        db.commit()
        db.refresh(call_row)
    return call_row
