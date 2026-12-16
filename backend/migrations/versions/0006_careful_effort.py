"""reasoning level for steps where a mistake spoils what follows

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_configurations", sa.Column("careful_effort", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("model_configurations", "careful_effort")
