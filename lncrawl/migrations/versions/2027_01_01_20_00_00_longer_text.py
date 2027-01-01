"""longer text

Revision ID: 8e52d7a4b1c6
Revises: c41b7e0d95f2
Create Date: 2027-01-01 20:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlmodel.sql.sqltypes import AutoString

# revision identifiers, used by Alembic.
revision: str = "8e52d7a4b1c6"
down_revision: Union[str, Sequence[str], None] = "c41b7e0d95f2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

try:
    dialect = op.get_context().dialect.name
except Exception:
    dialect = ""

NOT_NULL = {
    "announcements": ["title"],
    "artifacts": ["file_name"],
    "chapter_images": ["url"],
    "chapter_translations": ["chapter_title"],
    "chapters": ["url", "title"],
    "novel_translations": ["title"],
    "novels": ["title"],
    "volume_translations": ["volume_title"],
    "volumes": ["title"],
}
NULLABLE = {
    "jobs": ["error"],
    "libraries": ["description"],
    "novel_translations": ["authors", "synopsis"],
    "novels": ["authors", "synopsis", "cover_url"],
    "tags": ["description"],
}
EXACT = {
    "novels": ("url", 768),
    "novel_tags": ("tag_name", 255),
    "tags": ("name", 255),
}


def upgrade() -> None:
    """Upgrade schema."""
    alter_columns(AutoString(), sa.Text())
    if dialect != "mysql":
        return
    for table, (column, length) in EXACT.items():
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.alter_column(
                column,
                existing_type=AutoString(),
                type_=sa.String(length, collation="utf8mb4_bin"),
                existing_nullable=False,
            )


def downgrade() -> None:
    """Downgrade schema."""
    if dialect == "mysql":
        for table, (column, length) in EXACT.items():
            with op.batch_alter_table(table, schema=None) as batch_op:
                batch_op.alter_column(
                    column,
                    existing_type=sa.String(length, collation="utf8mb4_bin"),
                    type_=AutoString(),
                    existing_nullable=False,
                )
    alter_columns(sa.Text(), AutoString())


def alter_columns(old: sa.types.TypeEngine, new: sa.types.TypeEngine) -> None:
    for table in sorted({*NOT_NULL, *NULLABLE}):
        with op.batch_alter_table(table, schema=None) as batch_op:
            for columns, nullable in ((NOT_NULL, False), (NULLABLE, True)):
                for column in columns.get(table, []):
                    batch_op.alter_column(
                        column,
                        existing_type=old,
                        type_=new,
                        existing_nullable=nullable,
                    )
