"""Push a qualified lead + call summary to HubSpot (RR-7).

## Trigger point

Called directly from the end of ``app.post_call_analysis.run_call_analysis``,
once it has both a ``Call`` row with ``summary``/``qualification_score``/
``is_qualified_lead`` just persisted *and* the ``CallAnalysis`` object those
were persisted from. That's the first point where the ``Lead`` row (created
mid-call by ``/tools/upsert-lead``, RR-5) and the analysis result (RR-6)
both exist together, and it doesn't add any dependency on Retell's own event
ordering (e.g. waiting on a later ``call_analyzed`` webhook). Pulled out into
its own module/function (rather than inlined in ``post_call_analysis.py``)
because it's a distinct external integration with its own docstring's worth
of HubSpot-specific reasoning — keeping it separate keeps that reasoning
next to the code it explains instead of mixed into the LLM-analysis
module's own.

## Qualification gate: the new ``calls.is_qualified_lead`` column

Gates on ``CallAnalysis.is_qualified_lead`` directly — the boolean the model's
structured analysis already computed, passed in by the caller right after
it's computed, before it's discarded. This was a deliberate choice over the
two alternatives:

- Re-deriving "qualified" from ``qualification_score`` via some threshold
  (e.g. ``>= 0.6``) would mean picking an arbitrary cutoff on a continuous
  score that was never designed to be thresholded — ``CallAnalysis``'s own
  docstring describes ``qualification_score`` and ``is_qualified_lead`` as
  separate judgments (a 0.5 "real interest but missing info" call is
  explicitly it's own case, not simply "below some qualified/unqualified
  line").
- Parsing ``"Lead: qualified"`` back out of the flattened ``calls.summary``
  text would be re-deriving a worse boolean from text that exists only for
  humans to read, and would silently break if ``render_summary_text``'s
  wording ever changes.

So ``calls.is_qualified_lead`` (new column, see
``alembic/versions/7c1f3a9d4e2b_add_is_qualified_lead_to_calls.py``) is
persisted alongside ``summary``/``qualification_score`` specifically so it's
queryable on its own later (dashboard, analytics) without re-deriving it
either way — but the *gate* in this module uses the in-memory
``CallAnalysis`` value directly, since it's already in hand at the call
site and reading it straight off the object is strictly more direct than
reading the column back out of the DB row that was just written from it.

## Idempotency: two layers

1. The existing ``action_log`` pattern (``app/retell_webhook.py``,
   ``app/post_call_analysis.py``): an ``ActionLog`` row keyed by
   ``f"hubspot_sync:{call_id}"`` is inserted *before* calling HubSpot. A
   retried trigger for the *same call* (e.g. ``run_call_analysis`` somehow
   invoked twice for one ``call_id``) hits the unique constraint on
   ``external_event_id`` and is skipped — this call is never made twice for
   the same call.
2. HubSpot's own upsert-by-email-or-phone (``HubSpotClient.upsert_contact``,
   via ``POST /crm/v3/objects/contacts/batch/upsert`` — see
   ``app/hubspot_client.py`` for the exact docs this was confirmed against).
   This is defense-in-depth for a *different* scenario the ``action_log``
   layer doesn't cover: the same person calling in again on a *different*
   call (different ``call_id``) should update the same HubSpot contact, not
   create a second one. Layer 1 alone would happily sync twice in that case
   (different keys); HubSpot's own upsert is what prevents the duplicate
   contact.

## What gets pushed, and where

- The contact itself (name/phone/email) via ``upsert_contact``.
- The call summary + service requested as a **Note** engagement associated
  to that contact (``create_note``), not as custom contact properties —
  HubSpot's docs describe notes as the idiomatic place for this kind of
  free-text, call-specific detail, whereas a custom property would need
  its own one-time Properties-API setup this demo's no-live-account scope
  can't exercise. See ``app/hubspot_client.py``'s docstring for the exact
  endpoints/doc URLs.

A sync failure (missing token, HubSpot error, network error) is logged and
swallowed, same tradeoff ``run_call_analysis`` already documents for the LLM
call: no automatic retry, ``Lead.crm_synced`` simply stays ``False``.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.hubspot_client import HubSpotClient, HubSpotError
from app.models import ActionLog, Call, Lead
from app.post_call_analysis import CallAnalysis

logger = logging.getLogger("ringroute")


def _build_note_body(analysis: CallAnalysis) -> str:
    """Render the HubSpot note text from one call's analysis.

    Kept separate from ``CallAnalysis.render_summary_text`` (which renders
    the *internal* ``calls.summary`` column) — this is a different audience
    (a HubSpot user looking at the contact timeline) and is free to diverge
    in wording without touching the DB-facing renderer.
    """
    lines = [
        analysis.summary,
        f"Service requested: {analysis.service_requested or 'not stated'}",
        f"Urgency: {analysis.urgency}",
        f"Appointment booked on call: {'yes' if analysis.appointment_booked else 'no'}",
        "(Synced automatically from RingRoute post-call analysis.)",
    ]
    return "\n".join(lines)


def _get_access_token() -> str | None:
    return os.environ.get("HUBSPOT_ACCESS_TOKEN")


def sync_lead_to_hubspot(
    db: Session,
    call_row: Call,
    analysis: CallAnalysis,
    *,
    client: HubSpotClient | None = None,
) -> None:
    """Push ``call_row``'s lead to HubSpot, iff ``analysis`` says it's qualified.

    Never raises: called from the same background-task path as the LLM
    analysis it follows, with the same "log and swallow" failure contract
    documented in ``app.post_call_analysis.run_call_analysis``.
    """
    if not analysis.is_qualified_lead:
        logger.info("Call %s is not a qualified lead; skipping HubSpot sync", call_row.id)
        return

    lead = db.query(Lead).filter(Lead.call_id == call_row.id).one_or_none()
    if lead is None:
        logger.warning("Call %s is qualified but has no Lead row; skipping HubSpot sync", call_row.id)
        return

    if not lead.email and not lead.phone:
        logger.warning(
            "Call %s qualified lead has neither email nor phone; skipping HubSpot sync (lead_id=%s)",
            call_row.id,
            lead.id,
        )
        return

    # Layer 1 of idempotency: one sync attempt per call_id, ever. Inserted
    # only now (after the qualification/lead-shape checks above), since an
    # unqualified or lead-less call never did any HubSpot-bound work and so
    # has nothing to deduplicate.
    external_event_id = f"hubspot_sync:{call_row.id}"
    action_log = ActionLog(event_type="hubspot_sync", external_event_id=external_event_id, call_id=call_row.id)
    db.add(action_log)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.info("HubSpot sync already ran for call_id=%s; not retrying", call_row.id)
        return

    hubspot = client
    if hubspot is None:
        access_token = _get_access_token()
        if not access_token:
            logger.error(
                "HUBSPOT_ACCESS_TOKEN is not configured; cannot sync call_id=%s to HubSpot", call_row.id
            )
            return
        hubspot = HubSpotClient(access_token)

    try:
        # Layer 2 of idempotency: HubSpot's own upsert-by-email-or-phone, so
        # a different call from the same returning lead updates this same
        # contact rather than creating a duplicate.
        contact_id = hubspot.upsert_contact(email=lead.email, phone=lead.phone, name=lead.name)
        hubspot.create_note(contact_id=contact_id, body_text=_build_note_body(analysis))
    except HubSpotError:
        logger.exception("HubSpot sync failed for call_id=%s", call_row.id)
        return

    lead.hubspot_contact_id = contact_id
    lead.crm_synced = True
    lead.crm_synced_at = datetime.utcnow()
    db.add(lead)
    db.commit()
