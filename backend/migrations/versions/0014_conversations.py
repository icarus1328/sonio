"""the conversation of each agent, kept so that it can go on after a stop

Revision ID: 0014
Revises: 0013
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("conversation", postgresql.JSONB(), nullable=True))
    op.add_column("tasks", sa.Column("batch", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("tasks", "batch")
    op.drop_column("agent_runs", "conversation")
