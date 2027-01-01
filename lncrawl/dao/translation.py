from pydantic import computed_field
import sqlmodel as sa

from ..context import ctx
from ._base import BaseTable


class NovelTranslation(BaseTable, table=True):
    __tablename__ = "novel_translations"  # type: ignore
    __table_args__ = (
        sa.UniqueConstraint("novel_id", "language"),
        sa.Index("ix_novel_translation_lookup", "novel_id", "language"),
    )

    novel_id: str = sa.Field(
        foreign_key="novels.id",
        ondelete="CASCADE",
    )
    language: str = sa.Field(
        description="Target language code, e.g. 'fr'",
    )

    title: str = sa.Field(
        sa_type=sa.Text,
        description="Translated title of the novel",
    )
    authors: str | None = sa.Field(
        default=None,
        sa_type=sa.Text,
        description="Translated list of authors",
    )
    synopsis: str | None = sa.Field(
        default=None,
        sa_type=sa.Text,
        description="Translated synopsis or novel",
    )


class VolumeTranslation(BaseTable, table=True):
    __tablename__ = "volume_translations"  # type: ignore
    __table_args__ = (
        sa.UniqueConstraint("novel_id", "volume_serial", "language"),
        sa.Index("ix_volume_translation_lookup", "novel_id", "volume_serial", "language"),
    )

    novel_id: str = sa.Field(
        foreign_key="novels.id",
        ondelete="CASCADE",
    )
    volume_serial: int = sa.Field(
        description="volume serial number within the novel",
    )
    language: str = sa.Field(
        description="Target language code, e.g. 'fr'",
    )
    volume_title: str = sa.Field(
        sa_type=sa.Text,
        description="Translated title of the volume",
    )


class ChapterTranslation(BaseTable, table=True):
    __tablename__ = "chapter_translations"  # type: ignore
    __table_args__ = (
        sa.UniqueConstraint("novel_id", "chapter_serial", "language"),
        sa.Index("ix_chapter_translation_lookup", "novel_id", "chapter_serial", "language"),
    )

    novel_id: str = sa.Field(
        foreign_key="novels.id",
        ondelete="CASCADE",
    )
    chapter_serial: int = sa.Field(
        description="Chapter serial number within the novel",
    )
    language: str = sa.Field(
        description="Target language code, e.g. 'fr'",
    )
    chapter_title: str = sa.Field(
        sa_type=sa.Text,
        description="Translated title of the chapter",
    )
    content_hash: str = sa.Field(
        description="SHA256 of original content for cache invalidation",
    )

    @computed_field  # type: ignore[misc]
    @property
    def content_file(self) -> str:
        """Translation content file path"""
        return f"novels/{self.novel_id}/chapters/{self.chapter_serial:06}.{self.language}.zst"

    @computed_field  # type: ignore[misc]
    @property
    def is_available(self) -> bool:
        """Translation content file is available"""
        return ctx.files.exists(self.content_file)
