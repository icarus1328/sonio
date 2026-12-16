"""requirement generator

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def _common() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    op.add_column(
        "model_configurations", sa.Column("supports_vision", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.create_table(
        "requirement_chats",
        sa.Column("title", sa.Text(), nullable=False),
        *_common(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_requirement_chats")),
    )
    op.create_table(
        "requirement_messages",
        sa.Column("chat_id", sa.Text(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("stage", sa.Text(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("document", postgresql.JSONB(), nullable=True),
        sa.Column("model_ref", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        *_common(),
        sa.CheckConstraint("role IN ('user', 'assistant')", name=op.f("ck_requirement_messages_role")),
        sa.CheckConstraint(
            "status IN ('RUNNING', 'DONE', 'FAILED', 'CANCELLED')", name=op.f("ck_requirement_messages_status")
        ),
        sa.ForeignKeyConstraint(
            ["chat_id"],
            ["requirement_chats.id"],
            name=op.f("fk_requirement_messages_chat_id_requirement_chats"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_requirement_messages")),
        sa.UniqueConstraint("chat_id", "number", name=op.f("uq_requirement_messages_chat_id")),
    )
    op.create_index(op.f("ix_requirement_messages_chat_id"), "requirement_messages", ["chat_id"])
    op.create_table(
        "requirement_attachments",
        sa.Column("message_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("media_type", sa.Text(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        *_common(),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["requirement_messages.id"],
            name=op.f("fk_requirement_attachments_message_id_requirement_messages"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_requirement_attachments")),
    )
    op.create_index(op.f("ix_requirement_attachments_message_id"), "requirement_attachments", ["message_id"])


def downgrade() -> None:
    op.drop_table("requirement_attachments")
    op.drop_table("requirement_messages")
    op.drop_table("requirement_chats")
    op.drop_column("model_configurations", "supports_vision")
