"""user github sponsorship

The numbers of the two new tiers need nothing here: a tier is a small number in the
table, and the three there were keep theirs.

Revision ID: a3e9d1f04c72
Revises: 5d0c8e61b7f4
Create Date: 2026-12-30 12:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlmodel.sql.sqltypes import AutoString

# revision identifiers, used by Alembic.
revision: str = "a3e9d1f04c72"
down_revision: Union[str, Sequence[str], None] = "5d0c8e61b7f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

try:
    dialect = op.get_context().dialect.name
except Exception:
    dialect = ""


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.add_column(sa.Column("github_id", sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column("github_login", AutoString(), nullable=True))
        batch_op.add_column(sa.Column("sponsor_tier", sa.SmallInteger(), nullable=True))
        batch_op.create_index(batch_op.f("ix_users_github_id"), ["github_id"], unique=True)


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_users_github_id"))
        batch_op.drop_column("sponsor_tier")
        batch_op.drop_column("github_login")
        batch_op.drop_column("github_id")
