"""SQLAlchemy models for RingRoute.

Three core tables:

- ``calls``: one row per inbound (or, later, outbound) call. ``retell_call_id``
  is the external call id from the voice platform and is unique, so a
  repeated webhook for the same call can be detected.
- ``leads``: the qualified lead captured during (or after) a call, including
  CRM sync state. HubSpot was chosen as the CRM (RR-2).
- ``action_log``: an idempotency/action log. ``external_event_id`` carries a
  unique constraint, so inserting the same event twice raises an integrity
  error at the database level — callers use that to detect "already
  processed this event" instead of relying on application logic alone.
"""

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class Call(Base):
    __tablename__ = "calls"

    id = Column(Integer, primary_key=True)
    direction = Column(String, nullable=False, default="inbound", server_default="inbound")
    retell_call_id = Column(String, nullable=True, unique=True)
    status = Column(String, nullable=False, default="in_progress")
    started_at = Column(DateTime, nullable=False)
    ended_at = Column(DateTime, nullable=True)
    transcript = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    qualification_score = Column(Float, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())


class Lead(Base):
    __tablename__ = "leads"

    id = Column(Integer, primary_key=True)
    call_id = Column(Integer, ForeignKey("calls.id"), nullable=False)
    name = Column(String, nullable=True)
    phone = Column(String, nullable=True)
    email = Column(String, nullable=True)
    qualification_score = Column(Float, nullable=True)
    hubspot_contact_id = Column(String, nullable=True)
    crm_synced = Column(Boolean, nullable=False, default=False)
    crm_synced_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())


class ActionLog(Base):
    """Idempotency log: one row per externally-sourced event we've acted on.

    The unique constraint on ``external_event_id`` is the enforcement
    mechanism — a duplicate insert fails with an IntegrityError, which later
    tasks (RR-4/RR-5/RR-7/RR-8) use to detect replayed webhooks/CRM syncs/SMS
    sends. This table only provides that guarantee; it does not itself decide
    what counts as a duplicate.
    """

    __tablename__ = "action_log"
    __table_args__ = (UniqueConstraint("external_event_id", name="uq_action_log_external_event_id"),)

    id = Column(Integer, primary_key=True)
    event_type = Column(String, nullable=False)
    external_event_id = Column(String, nullable=False)
    call_id = Column(Integer, ForeignKey("calls.id"), nullable=True)
    processed_at = Column(DateTime, nullable=False, server_default=func.now())
