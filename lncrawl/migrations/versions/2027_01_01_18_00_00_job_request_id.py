"""job request id

Revision ID: c41b7e0d95f2
Revises: 3f6d81c0a5e9
Create Date: 2027-01-01 18:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlmodel.sql.sqltypes import AutoString

# revision identifiers, used by Alembic.
revision: str = "c41b7e0d95f2"
down_revision: Union[str, Sequence[str], None] = "3f6d81c0a5e9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("request_id", AutoString(), nullable=True))
        batch_op.create_index(
            "ix_jobs_open_requests",
            ["status", "user_id"],
            unique=False,
            postgresql_where=sa.text("parent_job_id IS NULL AND is_done IS false"),
            sqlite_where=sa.text("parent_job_id IS NULL AND is_done IS 0"),
        )
        batch_op.create_index(
            "ix_jobs_open_steps",
            ["request_id", "status", "type"],
            unique=False,
            postgresql_where=sa.text("is_done IS false"),
            sqlite_where=sa.text("is_done IS 0"),
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.drop_index("ix_jobs_open_steps")
        batch_op.drop_index("ix_jobs_open_requests")
        batch_op.drop_column("request_id")
