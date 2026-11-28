"""Wipe every call-related row, then reseed the demo rows, for a clean recording.

Live test calls leave rows behind (calls, leads, booked appointments, SMS
logs, action_log idempotency keys). A leftover booked appointment also blocks
that slot for the next test call. This deletes all of them and reruns
``scripts/seed_demo_data.py`` so the dashboard shows only the seeded examples
plus whatever call is placed during the recording.

Local demo database only: it refuses to run unless DATABASE_URL points at
localhost.

Usage::

    python -m scripts.reset_demo_db            # wipe + reseed
    python -m scripts.reset_demo_db --no-seed  # wipe only
"""

from __future__ import annotations

import argparse
import sys
from urllib.parse import urlparse

from app.db import DATABASE_URL, SessionLocal
from app.models import ActionLog, Appointment, Call, Lead, SmsMessage
from scripts import seed_demo_data


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--no-seed", action="store_true", help="Wipe only, don't reseed")
    args = parser.parse_args(argv)

    host = urlparse(DATABASE_URL).hostname
    if host not in ("localhost", "127.0.0.1"):
        sys.exit(f"Refusing to wipe a non-local database (host={host!r})")

    db = SessionLocal()
    try:
        # Children before parents (foreign keys to calls/leads).
        counts = {}
        for model in (SmsMessage, ActionLog, Appointment, Lead, Call):
            counts[model.__tablename__] = db.query(model).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()
    print("Deleted: " + ", ".join(f"{n} {t}" for t, n in counts.items()))

    if not args.no_seed:
        seed_demo_data.main()


if __name__ == "__main__":
    main()
