from pydantic import computed_field
import sqlmodel as sa

from ..context import ctx
from ._base import BaseTable


class Chapter(BaseTable, table=True):
    __tablename__ = "chapters"  # type: ignore
    __table_args__ = (
        sa.UniqueConstraint("novel_id", "serial"),
        sa.Index("ix_chapter_novel_id", "novel_id"),
        sa.Index("ix_chapter_novel_serial", "novel_id", "serial"),
        sa.Index("ix_chapter_novel_volume", "novel_id", "volume_id"),
        sa.Index("ix_chapter_volume_serial", "volume_id", "serial"),
    )

    novel_id: str = sa.Field(
        foreign_key="novels.id",
        ondelete="CASCADE",
    )
    serial: int = sa.Field(
        description="Serial number of the chapter",
    )
    volume_id: str | None = sa.Field(
        default=None,
        foreign_key="volumes.id",
        ondelete="SET NULL",
        nullable=True,
    )

    url: str = sa.Field(
        sa_type=sa.Text,
        description="Full URL of the chapter content page",
    )
    title: str = sa.Field(
        sa_type=sa.Text,
        description="Title of the chapter",
    )
    is_done: bool = sa.Field(
        default=False,
        description="Whether the content has been crawled",
    )

    @staticmethod
    def content_path(novel_id: str, serial: int) -> str:
        """Content file path, addressable without loading the row."""
        return f"novels/{novel_id}/chapters/{serial:06}.zst"

    @computed_field  # type: ignore[misc]
    @property
    def content_file(self) -> str:
        """Content file path"""
        return Chapter.content_path(self.novel_id, self.serial)

    @computed_field  # type: ignore[misc]
    @property
    def is_available(self) -> bool:
        """Content file is available"""
        return ctx.files.exists(self.content_file)
