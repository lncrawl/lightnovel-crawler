"""job list indexes

Revision ID: 5d0c8e61b7f4
Revises: c41f7be2a905
Create Date: 2026-12-30 00:20:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from lncrawl.migrations.mysql_indexes import drop_spare_index

# revision identifiers, used by Alembic.
revision: str = "5d0c8e61b7f4"
down_revision: Union[str, Sequence[str], None] = "c41f7be2a905"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

try:
    dialect = op.get_context().dialect.name
except Exception:
    dialect = ""


def upgrade() -> None:
    """Upgrade schema."""
    is_request = sa.text("parent_job_id IS NULL")
    op.create_index("ix_jobs_children", "jobs", ["parent_job_id", "created_at"])
    op.create_index(
        "ix_jobs_requests",
        "jobs",
        ["created_at"],
        postgresql_where=is_request,
        sqlite_where=is_request,
    )
    op.create_index(
        "ix_jobs_user_requests",
        "jobs",
        ["user_id", "created_at"],
        postgresql_where=is_request,
        sqlite_where=is_request,
    )
    op.drop_index("ix_jobs_parent_job_id", table_name="jobs")
    drop_spare_index("jobs", "jobs_user_id_fkey")


def downgrade() -> None:
    """Downgrade schema."""
    op.create_index("ix_jobs_parent_job_id", "jobs", ["parent_job_id"])
    if dialect == "mysql":
        op.create_index("jobs_user_id_fkey", "jobs", ["user_id"])
    op.drop_index("ix_jobs_user_requests", table_name="jobs")
    op.drop_index("ix_jobs_requests", table_name="jobs")
    op.drop_index("ix_jobs_children", table_name="jobs")
