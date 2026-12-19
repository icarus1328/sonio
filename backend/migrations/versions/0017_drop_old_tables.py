"""drop the tables and columns of the removed pipeline

Their content was saved with pg_dump before this ran on the developer's database, see docs/PROGRESS.md
(19 December 2026). Going back restores the columns as empty ones; the tables come back from that file.

Revision ID: 0017
Revises: 0016
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

_TABLES = (
    "test_results",
    "test_runs",
    "findings",
    "lessons",
    "task_dependencies",
    "model_evaluation_cases",
    "model_evaluations",
)


def upgrade() -> None:
    for table in _TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("ALTER TABLE tasks DROP COLUMN IF EXISTS milestone_id")
    op.execute("DROP TABLE IF EXISTS milestones")
    op.execute("ALTER TABLE tasks DROP COLUMN IF EXISTS crew")
    op.execute("ALTER TABLE tasks DROP COLUMN IF EXISTS race")
    op.execute("ALTER TABLE workflows DROP COLUMN IF EXISTS trial")


def downgrade() -> None:
    json = postgresql.JSONB(astext_type=sa.Text())
    op.add_column("workflows", sa.Column("trial", json, nullable=True))
    op.add_column("tasks", sa.Column("race", json, nullable=True))
    op.add_column("tasks", sa.Column("crew", json, nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.add_column("tasks", sa.Column("milestone_id", sa.Text(), nullable=True))
