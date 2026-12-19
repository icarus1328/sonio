"""working methods of the Superpowers skills for every model, unless the developer turns them off

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("model_configurations", "use_skills", server_default=sa.true())
    op.execute("UPDATE model_configurations SET use_skills = true")


def downgrade() -> None:
    op.alter_column("model_configurations", "use_skills", server_default=sa.false())
