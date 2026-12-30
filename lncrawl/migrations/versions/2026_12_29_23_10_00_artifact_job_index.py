"""artifact job index

Revision ID: c41f7be2a905
Revises: 7087828f0b08
Create Date: 2026-12-29 23:10:00.000000
"""

from typing import Sequence, Union

from alembic import op

from lncrawl.migrations.mysql_indexes import drop_spare_index

# revision identifiers, used by Alembic.
revision: str = "c41f7be2a905"
down_revision: Union[str, Sequence[str], None] = "7087828f0b08"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

try:
    dialect = op.get_context().dialect.name
except Exception:
    dialect = ""


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("artifacts", schema=None) as batch_op:
        batch_op.create_index("ix_artifacts_job_id", ["job_id"], unique=False)
    drop_spare_index("artifacts", "artifacts_job_id_fkey")


def downgrade() -> None:
    """Downgrade schema."""
    if dialect == "mysql":
        op.create_index("artifacts_job_id_fkey", "artifacts", ["job_id"])
    with op.batch_alter_table("artifacts", schema=None) as batch_op:
        batch_op.drop_index("ix_artifacts_job_id")
