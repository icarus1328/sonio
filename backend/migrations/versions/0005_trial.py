"""trial run of the finished program

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workflows", sa.Column("trial", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("workflows", "trial")
