from pydantic import computed_field
import sqlmodel as sa

from ..context import ctx
from ._base import BaseTable


class ChapterImage(BaseTable, table=True):
    __tablename__ = "chapter_images"  # type: ignore
    __table_args__ = (
        sa.Index("ix_chapter_image_chapter", "chapter_id"),
        sa.Index("ix_chapter_image_novel", "novel_id"),
    )

    novel_id: str = sa.Field(
        foreign_key="novels.id",
        ondelete="CASCADE",
    )
    chapter_id: str = sa.Field(
        foreign_key="chapters.id",
        ondelete="CASCADE",
    )

    url: str = sa.Field(
        sa_type=sa.Text,
        description="Image URL",
    )
    is_done: bool = sa.Field(
        default=False,
        description="Whether the image has been downloaded",
    )

    @computed_field  # type: ignore[misc]
    @property
    def image_file(self) -> str:
        """Image file path"""
        return self.file_of(self.novel_id, self.id)

    @staticmethod
    def file_of(novel_id: str, image_id: str) -> str:
        return f"novels/{novel_id}/images/{image_id}.jpg"

    @computed_field  # type: ignore[misc]
    @property
    def is_available(self) -> bool:
        """Image file is available"""
        return ctx.files.exists(self.image_file)
