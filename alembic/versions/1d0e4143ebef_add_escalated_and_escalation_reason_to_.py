"""add escalated and escalation_reason to calls

Revision ID: 1d0e4143ebef
Revises: f66e29c73932
Create Date: 2026-10-21 03:54:57.621687

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '1d0e4143ebef'
down_revision: Union[str, None] = 'f66e29c73932'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # RR-9 part 1: a mid-call /tools/escalate endpoint (app/retell_tools.py)
    # records that this call was escalated to a human and why. Kept as its
    # own boolean + text pair rather than folded into calls.summary (free
    # text, not queryable/gate-able) or calls.qualification_score (a
    # different judgment entirely — a well-qualified call can still escalate,
    # and a poorly-qualified one might not) — same reasoning RR-7 already
    # used for calls.is_qualified_lead.
    # Unlike is_qualified_lead (null until post-call analysis runs),
    # "escalated" has a well-defined default the moment a call row exists at
    # all: it hasn't been escalated. False server_default so every existing
    # row backfills to false rather than an ambiguous null.
    op.add_column(
        'calls',
        sa.Column('escalated', sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column('calls', sa.Column('escalation_reason', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('calls', 'escalation_reason')
    op.drop_column('calls', 'escalated')
