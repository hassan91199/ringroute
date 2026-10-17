"""SQLAlchemy model stubs for RingRoute.

These define the shape of the two core tables only. No migrations yet —
Alembic migrations will be added once the schema is less likely to keep
changing.
"""

from sqlalchemy import Column, DateTime, Float, Boolean, ForeignKey, Integer, String, Text
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class Call(Base):
    __tablename__ = "calls"

    id = Column(Integer, primary_key=True)
    started_at = Column(DateTime, nullable=False)
    transcript = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    status = Column(String, nullable=False, default="in_progress")


class Lead(Base):
    __tablename__ = "leads"

    id = Column(Integer, primary_key=True)
    call_id = Column(Integer, ForeignKey("calls.id"), nullable=False)
    name = Column(String, nullable=True)
    phone = Column(String, nullable=True)
    qualification_score = Column(Float, nullable=True)
    crm_synced = Column(Boolean, nullable=False, default=False)
