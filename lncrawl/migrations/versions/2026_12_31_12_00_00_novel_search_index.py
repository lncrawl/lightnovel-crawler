"""novel search index

Revision ID: b94f07d2e6a1
Revises: e7b2c9a4d180
Create Date: 2026-12-31 12:00:00.000000
"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b94f07d2e6a1"
down_revision: Union[str, Sequence[str], None] = "e7b2c9a4d180"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

try:
    dialect = op.get_context().dialect.name
except Exception:
    dialect = ""


def upgrade() -> None:
    """Upgrade schema."""
    if dialect != "postgresql":
        return
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    with op.batch_alter_table("novels", schema=None) as batch_op:
        batch_op.create_index(
            "ix_novels_search",
            ["title", "authors", "synopsis"],
            unique=False,
            postgresql_using="gin",
            postgresql_ops={
                "title": "gin_trgm_ops",
                "authors": "gin_trgm_ops",
                "synopsis": "gin_trgm_ops",
            },
        )


def downgrade() -> None:
    """Downgrade schema."""
    if dialect != "postgresql":
        return
    with op.batch_alter_table("novels", schema=None) as batch_op:
        batch_op.drop_index("ix_novels_search")
