"""engineering skills

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "model_configurations", sa.Column("use_skills", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column(
        "agent_runs",
        sa.Column("skills", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column("agent_runs", "skills")
    op.drop_column("model_configurations", "use_skills")
