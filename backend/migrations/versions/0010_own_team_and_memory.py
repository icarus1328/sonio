"""the developer's own team, competing agents, messages to agents, and lessons

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def _keys(table: str) -> list[sa.SchemaItem]:
    found: list[sa.SchemaItem] = [
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workflow_id", sa.Text(), nullable=False),
        sa.Column("task_id", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=f"pk_{table}"),
    ]
    for column, other in (("workflow_id", "workflows"), ("task_id", "tasks")):
        name = f"fk_{table}_{column}_{other}"
        found.append(sa.ForeignKeyConstraint([column], [f"{other}.id"], name=name, ondelete="CASCADE"))
    return found


def upgrade() -> None:
    op.add_column("tasks", sa.Column("crew", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.add_column("tasks", sa.Column("race", postgresql.JSONB(), nullable=True))
    op.add_column("workflows", sa.Column("pull_request", sa.Text(), nullable=True))
    op.add_column("agent_definitions", sa.Column("base_role", sa.Text(), nullable=True))
    op.add_column("agent_definitions", sa.Column("extra", sa.Text(), nullable=True))
    op.create_table(
        "instructions",
        *_keys("instructions"),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("done", sa.Boolean(), nullable=True),
    )
    op.create_index("ix_instructions_workflow_id", "instructions", ["workflow_id"])
    op.create_index("ix_instructions_task_id", "instructions", ["task_id"])
    op.create_table(
        "lessons",
        *_keys("lessons"),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("problem", sa.Text(), nullable=False),
        sa.Column("cause", sa.Text(), nullable=False),
        sa.Column("remedy", sa.Text(), nullable=False),
        sa.Column("files", postgresql.JSONB(), nullable=False),
        sa.Column("solved", sa.Boolean(), nullable=True),
        sa.Column("times", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name="fk_lessons_project_id_projects", ondelete="CASCADE"
        ),
    )
    for column in ("project_id", "workflow_id", "task_id"):
        op.create_index(f"ix_lessons_{column}", "lessons", [column])


def downgrade() -> None:
    op.drop_table("lessons")
    op.drop_table("instructions")
    for table, column in (
        ("agent_definitions", "extra"),
        ("agent_definitions", "base_role"),
        ("workflows", "pull_request"),
        ("tasks", "race"),
        ("tasks", "crew"),
    ):
        op.drop_column(table, column)
