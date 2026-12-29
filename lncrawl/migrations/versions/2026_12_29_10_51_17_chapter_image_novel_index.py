"""chapter image novel index

Revision ID: 7087828f0b08
Revises: 9768239ac8e4
Create Date: 2026-12-29 10:51:17.316233
"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7087828f0b08"
down_revision: Union[str, Sequence[str], None] = "9768239ac8e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

try:
    dialect = op.get_context().dialect.name
except Exception:
    dialect = ""


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("chapter_images", schema=None) as batch_op:
        batch_op.create_index("ix_chapter_image_novel", ["novel_id"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("chapter_images", schema=None) as batch_op:
        batch_op.drop_index("ix_chapter_image_novel")
