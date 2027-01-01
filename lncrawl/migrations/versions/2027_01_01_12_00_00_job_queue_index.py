"""job queue index

Revision ID: 3f6d81c0a5e9
Revises: b94f07d2e6a1
Create Date: 2027-01-01 12:00:00.000000
"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3f6d81c0a5e9"
down_revision: Union[str, Sequence[str], None] = "b94f07d2e6a1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.create_index("ix_jobs_queue", ["status", "type"], unique=False)
        batch_op.drop_index("ix_jobs_scheduler")
        batch_op.drop_index("ix_jobs_ordering")


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.create_index(
            "ix_jobs_ordering", ["priority", "user_id", "updated_at"], unique=False
        )
        batch_op.create_index("ix_jobs_scheduler", ["status", "done", "type"], unique=False)
        batch_op.drop_index("ix_jobs_queue")
