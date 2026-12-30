"""chapter volume index

Revision ID: e7b2c9a4d180
Revises: a3e9d1f04c72
Create Date: 2026-12-30 18:30:00.000000
"""

from typing import Sequence, Union

from alembic import op

from lncrawl.migrations.mysql_indexes import drop_spare_index

# revision identifiers, used by Alembic.
revision: str = "e7b2c9a4d180"
down_revision: Union[str, Sequence[str], None] = "a3e9d1f04c72"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

try:
    dialect = op.get_context().dialect.name
except Exception:
    dialect = ""


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("chapters", schema=None) as batch_op:
        batch_op.create_index("ix_chapter_volume_serial", ["volume_id", "serial"], unique=False)
    drop_spare_index("chapters", "chapters_volume_id_fkey")


def downgrade() -> None:
    """Downgrade schema."""
    if dialect == "mysql":
        op.create_index("chapters_volume_id_fkey", "chapters", ["volume_id"])
    with op.batch_alter_table("chapters", schema=None) as batch_op:
        batch_op.drop_index("ix_chapter_volume_serial")
