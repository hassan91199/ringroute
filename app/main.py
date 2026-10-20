"""RingRoute FastAPI app: Retell AI inbound call webhook receiver.

RR-4. This supersedes the earlier generic ``/webhook/voice-event`` scaffold
from RR-1, which accepted any JSON with no real provider wired up. Retell AI
was decided as the voice platform in an earlier step, so the webhook is now
Retell-specific: signature-verified per Retell's documented HMAC scheme (see
``app/retell_webhook.py``), and deduplicated via the ``action_log`` table's
unique ``external_event_id`` constraint so a retried delivery doesn't get
reprocessed.

Still out of scope here (separate tasks): booking/availability tool-calling
endpoints (RR-5), CRM sync (RR-7), SMS (RR-8).
"""

import logging
import os
from datetime import datetime, timezone

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import ActionLog, Call
from app.retell_webhook import SIGNATURE_HEADER, verify_signature

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ringroute")

app = FastAPI(title="RingRoute")

RETELL_API_KEY = os.environ.get("RETELL_API_KEY")

# The call-lifecycle events this receiver understands. Retell also has
# transcript_updated and transfer_* events; the agent config's webhook_events
# only subscribes to these three, but unknown event types are logged and
# acknowledged rather than rejected, in case that ever changes.
_HANDLED_EVENTS = {"call_started", "call_ended", "call_analyzed"}


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


def _ms_to_datetime(ms) -> datetime | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def _get_or_create_call(db: Session, call_payload: dict) -> Call:
    """Find the Call row for this Retell call, creating a bare one if needed.

    This is safe to run on every delivery (including replays): it only
    inserts when no row exists yet for ``retell_call_id``, so it never
    duplicates a call row. Event-specific field updates are applied
    separately, after the idempotency check.
    """
    retell_call_id = call_payload.get("call_id")
    call_row = db.query(Call).filter(Call.retell_call_id == retell_call_id).one_or_none()
    if call_row is None:
        call_row = Call(
            retell_call_id=retell_call_id,
            direction=call_payload.get("direction") or "inbound",
            status="registered",
            started_at=_ms_to_datetime(call_payload.get("start_timestamp")) or datetime.utcnow(),
        )
        db.add(call_row)
        db.commit()
        db.refresh(call_row)
    return call_row


def _apply_event(db: Session, event: str, call_row: Call, call_payload: dict) -> None:
    if event == "call_started":
        call_row.status = "in_progress"
        if call_payload.get("start_timestamp") is not None:
            call_row.started_at = _ms_to_datetime(call_payload["start_timestamp"])
        if call_payload.get("direction"):
            call_row.direction = call_payload["direction"]
    elif event == "call_ended":
        call_row.status = "ended"
        call_row.ended_at = _ms_to_datetime(call_payload.get("end_timestamp")) or datetime.utcnow()
        if call_payload.get("transcript") is not None:
            call_row.transcript = call_payload["transcript"]
    elif event == "call_analyzed":
        call_analysis = call_payload.get("call_analysis") or {}
        if call_analysis.get("call_summary") is not None:
            call_row.summary = call_analysis["call_summary"]
        if call_analysis.get("call_successful") is not None:
            call_row.qualification_score = 1.0 if call_analysis["call_successful"] else 0.0
    else:
        logger.info("Received unhandled Retell event type: %s", event)
        return

    db.add(call_row)
    db.commit()


@app.post("/webhook/retell")
async def retell_webhook(request: Request, db: Session = Depends(get_db)) -> Response:
    """Retell call-lifecycle webhook receiver.

    Verifies the ``X-Retell-Signature`` header per Retell's documented
    HMAC-SHA256 scheme, then records/updates the corresponding ``calls`` row
    for ``call_started``, ``call_ended``, and ``call_analyzed`` events.
    Idempotent: a replayed event (same call + event type) is caught by the
    unique constraint on ``action_log.external_event_id`` and is not
    reprocessed.

    Per Retell's docs, the expected response is a bare 2xx with no body.
    """
    raw_body = await request.body()
    signature = request.headers.get(SIGNATURE_HEADER)

    if not RETELL_API_KEY:
        logger.error("RETELL_API_KEY is not configured; rejecting webhook")
        return Response(status_code=401)

    if not verify_signature(raw_body, signature, RETELL_API_KEY):
        logger.warning("Rejected Retell webhook with invalid or missing signature")
        return Response(status_code=401)

    payload = await request.json()
    event = payload.get("event")
    call_payload = payload.get("call") or {}
    retell_call_id = call_payload.get("call_id")

    if not event or not retell_call_id:
        logger.warning("Rejected Retell webhook missing event or call.call_id")
        return Response(status_code=400)

    call_row = _get_or_create_call(db, call_payload)

    # Retell doesn't send a dedicated event id, so the dedupe key is the
    # (call, event type) pair — each lifecycle event happens at most once per
    # call. This is inserted *before* applying event-specific field updates,
    # so a duplicate delivery is caught here and never reaches _apply_event.
    external_event_id = f"{retell_call_id}:{event}"
    action_log = ActionLog(event_type=event, external_event_id=external_event_id, call_id=call_row.id)
    db.add(action_log)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.info("Duplicate Retell webhook event %s; not reprocessing", external_event_id)
        return Response(status_code=204)

    _apply_event(db, event, call_row, call_payload)
    return Response(status_code=204)
