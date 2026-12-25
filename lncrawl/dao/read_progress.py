import sqlmodel as sa

from ..utils.time_utils import current_timestamp


class ReadProgress(sa.SQLModel, table=True):
    """What a user has read of a novel. One row for the novel, however many chapters it has."""

    __tablename__ = "read_progress"  # type: ignore
    __table_args__ = (
        sa.Index("ix_read_progress_user_read_at", "user_id", "read_at"),
        sa.Index("ix_read_progress_novel_id", "novel_id"),
    )

    user_id: str = sa.Field(foreign_key="users.id", ondelete="CASCADE", primary_key=True)
    novel_id: str = sa.Field(foreign_key="novels.id", ondelete="CASCADE", primary_key=True)
    read_at: int = sa.Field(default_factory=current_timestamp, sa_type=sa.BigInteger)
    read_count: int = sa.Field(description="How many chapters are read")
    last_serial: int = sa.Field(description="Serial number of the chapter read last")
    serials: str = sa.Field(
        sa_type=sa.Text,
        description="Serial numbers of the chapters read, such as `1-120,122-310`",
    )
