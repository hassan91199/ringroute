"""Mirror the seeded demo leads into HubSpot, or remove them again.

``scripts/seed_demo_data.py`` fills the local DB with fictional calls. This
pushes the qualified ones to HubSpot through the same client the live sync
uses (``HubSpotClient.upsert_contact`` + ``create_note``), so the Contacts page
looks like a business that has been taking calls. It then writes the HubSpot
ids back onto the seeded ``Lead`` rows.

The ids it creates are saved to ``scripts/.hubspot_demo_seed.json``
(gitignored) so ``--delete`` can remove exactly those contacts and notes and
nothing else. Seeded contacts all use example.com emails and 555-01xx numbers.

Usage::

    python -m scripts.seed_hubspot_demo            # create contacts + notes
    python -m scripts.seed_hubspot_demo --delete   # remove them
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv

from app.db import SessionLocal
from app.hubspot_client import HubSpotClient
from app.models import Call, Lead

STATE_FILE = Path(__file__).resolve().parent / ".hubspot_demo_seed.json"
_SEED_PREFIX = "demo-seed-"


def _token() -> str:
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    token = os.environ.get("HUBSPOT_ACCESS_TOKEN")
    if not token:
        sys.exit("HUBSPOT_ACCESS_TOKEN is not set (put it in .env)")
    return token


def seed() -> None:
    if STATE_FILE.exists():
        sys.exit(f"{STATE_FILE.name} exists; run with --delete first so notes aren't duplicated")

    client = HubSpotClient(_token())
    state: dict[str, list[str]] = {"contacts": [], "notes": []}
    db = SessionLocal()
    try:
        rows = (
            db.query(Lead, Call)
            .join(Call, Lead.call_id == Call.id)
            .filter(Call.retell_call_id.like(f"{_SEED_PREFIX}%"), Call.is_qualified_lead.is_(True))
            .order_by(Call.started_at)
            .all()
        )
        try:
            for lead, call in rows:
                contact_id = client.upsert_contact(email=lead.email, phone=lead.phone, name=lead.name)
                state["contacts"].append(contact_id)
                ended = call.ended_at.replace(tzinfo=timezone.utc)
                note_id = client.create_note(contact_id=contact_id, body_text=call.summary, timestamp=ended)
                state["notes"].append(note_id)
                lead.hubspot_contact_id = contact_id
                lead.crm_synced = True
                lead.crm_synced_at = call.ended_at
                print(f"{lead.name}: contact {contact_id}, note {note_id}")
            db.commit()
        finally:
            STATE_FILE.write_text(json.dumps(state, indent=2) + "\n")
    finally:
        db.close()
    print(f"Created {len(state['contacts'])} contacts; ids saved to {STATE_FILE.name}")


def delete() -> None:
    if not STATE_FILE.exists():
        sys.exit(f"No {STATE_FILE.name}; nothing to delete")
    state = json.loads(STATE_FILE.read_text())
    headers = {"Authorization": f"Bearer {_token()}"}
    failed = False
    with httpx.Client(base_url="https://api.hubapi.com", headers=headers, timeout=15) as http:
        for kind in ("notes", "contacts"):
            for object_id in state.get(kind, []):
                resp = http.delete(f"/crm/v3/objects/{kind}/{object_id}")
                ok = resp.status_code in (204, 404)
                failed |= not ok
                print(f"delete {kind[:-1]} {object_id}: {resp.status_code}")
    if failed:
        sys.exit("Some deletes failed; state file kept so you can retry")
    STATE_FILE.unlink()
    print(f"Deleted; removed {STATE_FILE.name} ({datetime.now():%H:%M})")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--delete", action="store_true", help="Remove the contacts and notes this script created")
    args = parser.parse_args(argv)
    delete() if args.delete else seed()


if __name__ == "__main__":
    main()
