"""Database engine/session setup for RingRoute.

Mirrors the ``DATABASE_URL`` convention already used by ``alembic/env.py``:
load the repo's ``.env`` file (if present) and read ``DATABASE_URL`` from the
environment, falling back to the docker-compose default.
"""

import os

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://ringroute:ringroute@localhost:5432/ringroute")

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db() -> Session:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
