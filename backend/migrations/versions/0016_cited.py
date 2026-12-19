"""the tool calls that the verify agent names as evidence for a criterion, and how a model changes files

Revision ID: 0016
Revises: 0015
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "acceptance_criteria",
        sa.Column(
            "cited", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
    )

    op.add_column("model_configurations", sa.Column("edit_format", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("model_configurations", "edit_format")
    op.drop_column("acceptance_criteria", "cited")
