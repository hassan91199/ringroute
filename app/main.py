"""RingRoute FastAPI app: Retell AI inbound call webhook receiver.

RR-4. This supersedes the earlier generic ``/webhook/voice-event`` scaffold
from RR-1, which accepted any JSON with no real provider wired up. Retell AI
was decided as the voice platform in an earlier step, so the webhook is now
Retell-specific: signature-verified per Retell's documented HMAC scheme (see
``app/retell_webhook.py``), and deduplicated via the ``action_log`` table's
unique ``external_event_id`` constraint so a retried delivery doesn't get
reprocessed.

RR-6 adds real post-call analysis: once ``call_ended`` lands with a
transcript, an OpenAI structured-output call generates a structured summary and
qualification score (``app/post_call_analysis.py``), replacing the earlier
placeholder that just mirrored Retell's own ``call_analysis.call_successful``
boolean on the later ``call_analyzed`` event.

RR-8 adds the inbound half of 2-way SMS: ``/webhook/twilio-sms``, a second,
independent webhook receiver (different provider, different signature
scheme — see ``app/twilio_signature.py``) that Twilio calls when a lead
replies to the outbound follow-up text (``app/sms_outbound.py``, chained off
the same ``run_call_analysis`` run as RR-7's HubSpot sync). See
``app/sms_inbound.py`` for the (deliberately minimal) reply-handling logic.

RR-10 adds the dashboard's read API (``app/dashboard_api.py``, mounted
below): read-only ``GET /api/calls`` / ``GET /api/calls/{id}`` endpoints the
Next.js dashboard (``dashboard/``) reads from, server-to-server. No changes
to the Retell/Twilio/HubSpot integration logic above.
"""

import logging
import os
from datetime import datetime

from dotenv import load_dotenv
from fastapi import BackgroundTasks, Depends, FastAPI, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.calls import get_or_create_call, ms_to_datetime
from app.dashboard_api import router as dashboard_api_router
from app.db import get_db
from app.models import ActionLog, Call
from app.post_call_analysis import run_call_analysis
from app.retell_tools import router as retell_tools_router
from app.retell_webhook import SIGNATURE_HEADER, verify_signature
from app.sms_inbound import handle_inbound_sms
from app.twilio_signature import verify_twilio_signature

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ringroute")

app = FastAPI(title="RingRoute")
app.include_router(retell_tools_router)
app.include_router(dashboard_api_router)

RETELL_API_KEY = os.environ.get("RETELL_API_KEY")

# The call-lifecycle events this receiver understands. Retell also has
# transcript_updated and transfer_* events; the agent config's webhook_events
# only subscribes to these three, but unknown event types are logged and
# acknowledged rather than rejected, in case that ever changes.
_HANDLED_EVENTS = {"call_started", "call_ended", "call_analyzed"}


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


def _get_or_create_call(db: Session, call_payload: dict) -> Call:
    """Find the Call row for this Retell call, creating a bare one if needed.

    Thin wrapper around the shared ``app.calls.get_or_create_call`` (also
    used by the mid-call tool endpoints in ``app/retell_tools.py``, RR-5)
    that adapts it to the webhook's ``call`` payload shape. This is safe to
    run on every delivery (including replays): it only inserts when no row
    exists yet for ``retell_call_id``, so it never duplicates a call row.
    Event-specific field updates are applied separately, after the
    idempotency check.
    """
    return get_or_create_call(
        db,
        retell_call_id=call_payload.get("call_id"),
        direction=call_payload.get("direction"),
        start_timestamp_ms=call_payload.get("start_timestamp"),
    )


def _apply_event(db: Session, event: str, call_row: Call, call_payload: dict, background_tasks: BackgroundTasks) -> None:
    if event == "call_started":
        call_row.status = "in_progress"
        if call_payload.get("start_timestamp") is not None:
            call_row.started_at = ms_to_datetime(call_payload["start_timestamp"])
        if call_payload.get("direction"):
            call_row.direction = call_payload["direction"]
    elif event == "call_ended":
        call_row.status = "ended"
        call_row.ended_at = ms_to_datetime(call_payload.get("end_timestamp")) or datetime.utcnow()
        if call_payload.get("transcript") is not None:
            call_row.transcript = call_payload["transcript"]
    elif event == "call_analyzed":
        # RR-6: this no longer mirrors Retell's own call_analysis.call_summary/
        # call_successful into calls.summary/qualification_score — those were
        # a placeholder. Our own structured analysis (app/post_call_analysis.py)
        # is already scheduled off call_ended, as soon as the transcript is
        # available, which is a better signal for this business's
        # qualification flow than Retell's generic success flag. call_analyzed
        # is still accepted and deduplicated here (see the action_log check
        # below) so a webhook subscription that includes it doesn't log as
        # "unhandled" — there's just nothing left to persist from it.
        logger.info(
            "call_analyzed received for retell_call_id=%s; no-op (RR-6 analysis already runs off call_ended)",
            call_row.retell_call_id,
        )
        return
    else:
        logger.info("Received unhandled Retell event type: %s", event)
        return

    db.add(call_row)
    db.commit()

    if event == "call_ended" and call_row.transcript:
        background_tasks.add_task(run_call_analysis, call_row.id, call_row.transcript)


@app.post("/webhook/retell")
async def retell_webhook(request: Request, background_tasks: BackgroundTasks, db: Session = Depends(get_db)) -> Response:
    """Retell call-lifecycle webhook receiver.

    Verifies the ``X-Retell-Signature`` header per Retell's documented
    HMAC-SHA256 scheme, then records/updates the corresponding ``calls`` row
    for ``call_started``, ``call_ended``, and ``call_analyzed`` events. On
    ``call_ended``, also schedules the real post-call analysis (RR-6, see
    ``app/post_call_analysis.py``) as a background task so a slow LLM call
    never holds the webhook response open. Idempotent: a replayed event
    (same call + event type) is caught by the unique constraint on
    ``action_log.external_event_id`` and is not reprocessed — which also
    means the background analysis task is never (re-)scheduled for a
    duplicate delivery.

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

    _apply_event(db, event, call_row, call_payload, background_tasks)
    return Response(status_code=204)


# Empty TwiML, used both for an accepted inbound SMS (no auto-reply desired)
# and is otherwise N/A for a rejected one (those return a bare 401, not
# TwiML — there's nothing to interpret if the signature didn't even verify).
# Per Twilio's docs (https://www.twilio.com/docs/messaging/twiml — confirmed
# live this session): a webhook response is run through the TwiML
# interpreter and must be a root <Response> element; an empty <Response/>
# with a text/xml Content-Type is the documented way to accept a message
# with no automated reply (the docs state this explicitly for *status*
# callbacks and don't separately confirm it for inbound-message webhooks,
# but it's the same "accept, say nothing" case and content-type rule, and a
# bare empty body risks Twilio treating it as invalid TwiML rather than "no
# reply").
_EMPTY_TWIML_RESPONSE = Response(content="<Response/>", media_type="text/xml")


def _twilio_webhook_url(request: Request) -> str:
    """The exact URL Twilio's signature was computed over.

    Twilio signs the full URL (scheme + host + path + query) it actually
    called. Behind a reverse proxy/tunnel, what this app sees as
    ``request.url`` can differ from that (stripped/added port, http vs.
    https) — this repo has no live deployment to observe that against (see
    README's Deployment policy), so ``PUBLIC_BASE_URL`` is an escape hatch
    to override the scheme+host if a real deployment ever needs it. Left
    unset, this just uses the request as FastAPI/uvicorn sees it, which is
    the correct, and only testable, behavior for this demo's local/no-proxy
    setup.
    """
    base_override = os.environ.get("PUBLIC_BASE_URL")
    if not base_override:
        return str(request.url)
    path_and_query = request.url.path
    if request.url.query:
        path_and_query += f"?{request.url.query}"
    return base_override.rstrip("/") + path_and_query


@app.post("/webhook/twilio-sms")
async def twilio_sms_webhook(request: Request, db: Session = Depends(get_db)) -> Response:
    """Inbound SMS webhook (RR-8): Twilio calls this when a lead replies to
    the outbound follow-up text.

    Verifies ``X-Twilio-Signature`` per Twilio's documented HMAC-SHA1 scheme
    (``app/twilio_signature.py`` — a different mechanism from Retell's own
    ``X-Retell-Signature``), rejecting an invalid/missing signature with a
    bare 401. On a valid signature, delegates to ``app.sms_inbound.
    handle_inbound_sms`` for the (deliberately minimal) lookup/log/
    confirm-reply logic. On success, returns an empty TwiML ``<Response/>``
    — Twilio's documented way to accept a message with no automated reply.
    An unexpected error out of ``handle_inbound_sms`` (e.g. a DB error) is
    *not* caught here: it propagates into FastAPI's default 500 response, so
    Twilio sees a real failure and can retry, rather than this route
    reporting success for a delivery that was never actually processed
    (RR-9 reliability-audit fix — see ``app.sms_inbound``'s module
    docstring).

    Twilio's inbound-message payload is form-encoded
    (``application/x-www-form-urlencoded``), not JSON — confirmed live
    against Twilio's docs this session, not assumed.
    """
    form = await request.form()
    params = {key: str(value) for key, value in form.items()}

    auth_token = os.environ.get("TWILIO_AUTH_TOKEN")
    signature = request.headers.get("X-Twilio-Signature")
    url = _twilio_webhook_url(request)

    if not verify_twilio_signature(url, params, signature, auth_token):
        logger.warning("Rejected Twilio SMS webhook with invalid or missing signature")
        return Response(status_code=401)

    handle_inbound_sms(db, params)
    return _EMPTY_TWIML_RESPONSE
