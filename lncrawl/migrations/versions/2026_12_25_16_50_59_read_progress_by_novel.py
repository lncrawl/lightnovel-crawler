"""read progress by novel

Revision ID: 9768239ac8e4
Revises: 064c024aa744
Create Date: 2026-12-25 16:50:59.368033
"""

from typing import Sequence, Union

from alembic import op
import sqlmodel as sa

from lncrawl.migrations.read_history import convert_read_history, restore_read_history

# revision identifiers, used by Alembic.
revision: str = "9768239ac8e4"
down_revision: Union[str, Sequence[str], None] = "064c024aa744"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

try:
    dialect = op.get_context().dialect.name
except Exception:
    dialect = ""


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "read_progress",
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("novel_id", sa.String(), nullable=False),
        sa.Column("read_at", sa.BigInteger(), nullable=False),
        sa.Column("read_count", sa.Integer(), nullable=False),
        sa.Column("last_serial", sa.Integer(), nullable=False),
        sa.Column("serials", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["novel_id"], ["novels.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "novel_id"),
    )
    with op.batch_alter_table("read_progress", schema=None) as batch_op:
        batch_op.create_index("ix_read_progress_novel_id", ["novel_id"], unique=False)
        batch_op.create_index("ix_read_progress_user_read_at", ["user_id", "read_at"], unique=False)

    convert_read_history(op.get_bind())

    with op.batch_alter_table("read_history", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_read_history_user_created"))

    op.drop_table("read_history")


def downgrade() -> None:
    """Downgrade schema."""
    op.create_table(
        "read_history",
        sa.Column("id", sa.INTEGER(), nullable=False),
        sa.Column("created_at", sa.BIGINT(), nullable=False),
        sa.Column("user_id", sa.VARCHAR(), nullable=False),
        sa.Column("chapter_id", sa.VARCHAR(), nullable=False),
        sa.Column("novel_id", sa.VARCHAR(), nullable=False),
        sa.Column("volume_id", sa.VARCHAR(), nullable=True),
        sa.ForeignKeyConstraint(
            ["chapter_id"],
            ["chapters.id"],
            name=op.f("read_history_chapter_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["novel_id"],
            ["novels.id"],
            name=op.f("read_history_novel_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("read_history_user_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["volume_id"],
            ["volumes.id"],
            name=op.f("read_history_volume_id_fkey"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("read_history_pkey")),
        sa.UniqueConstraint(
            "user_id", "chapter_id", name=op.f("read_history_user_id_chapter_id_key")
        ),
    )
    with op.batch_alter_table("read_history", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_read_history_user_created"),
            ["user_id", "created_at"],
            unique=False,
        )

    restore_read_history(op.get_bind())

    with op.batch_alter_table("read_progress", schema=None) as batch_op:
        batch_op.drop_index("ix_read_progress_user_read_at")
        batch_op.drop_index("ix_read_progress_novel_id")

    op.drop_table("read_progress")
