"""add is_qualified_lead to calls

Revision ID: 7c1f3a9d4e2b
Revises: 2a0a6d8cb2a7
Create Date: 2026-10-21 14:05:12.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7c1f3a9d4e2b'
down_revision: Union[str, None] = '2a0a6d8cb2a7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # RR-7: persist the model's own is_qualified_lead judgment (already computed
    # in app/post_call_analysis.py's CallAnalysis, previously discarded after
    # rendering into the flattened calls.summary text) as a real, queryable
    # column — and the gate app/hubspot_sync.py uses to decide whether a call
    # gets pushed to HubSpot, instead of re-deriving a yes/no from
    # qualification_score or the summary text.
    op.add_column('calls', sa.Column('is_qualified_lead', sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column('calls', 'is_qualified_lead')
