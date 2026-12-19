"""what each model call used, cached input, and prices that the developer sets

Revision ID: 0015
Revises: 0014
"""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

_PRICES = ("price_input", "price_output", "price_cache_read", "price_cache_write")


def upgrade() -> None:
    for name in ("cache_read_tokens", "cache_write_tokens"):
        op.add_column("agent_runs", sa.Column(name, sa.Integer(), nullable=False, server_default="0"))
    for name in _PRICES:
        op.add_column("model_configurations", sa.Column(name, sa.Float(), nullable=True))
    op.create_table(
        "model_calls",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("agent_run_id", sa.Text(), nullable=False),
        sa.Column("workflow_id", sa.Text(), nullable=True),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("model_ref", sa.Text(), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_read_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_write_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_model_calls"),
        sa.ForeignKeyConstraint(
            ["agent_run_id"], ["agent_runs.id"], name="fk_model_calls_agent_run_id_agent_runs", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["workflow_id"], ["workflows.id"], name="fk_model_calls_workflow_id_workflows", ondelete="CASCADE"
        ),
    )
    op.create_index("ix_model_calls_agent_run_id", "model_calls", ["agent_run_id"])
    op.create_index("ix_model_calls_workflow_id", "model_calls", ["workflow_id"])


def downgrade() -> None:
    op.drop_table("model_calls")
    for name in _PRICES:
        op.drop_column("model_configurations", name)
    for name in ("cache_write_tokens", "cache_read_tokens"):
        op.drop_column("agent_runs", name)
