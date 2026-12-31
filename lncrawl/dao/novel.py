from pydantic import computed_field
from sqlalchemy import event
import sqlmodel as sa

from ..context import ctx
from ._base import BaseTable


class Novel(BaseTable, table=True):
    __tablename__ = "novels"  # type: ignore
    __table_args__ = (
        sa.Index(
            "ix_novels_search",
            "title",
            "authors",
            "synopsis",
            postgresql_using="gin",
            postgresql_ops={
                "title": "gin_trgm_ops",
                "authors": "gin_trgm_ops",
                "synopsis": "gin_trgm_ops",
            },
            info={"dialect": "postgresql"},
        ).ddl_if(dialect="postgresql"),
    )

    domain: str = sa.Field(index=True, description="Domain name of the source website")
    url: str = sa.Field(unique=True, description="Full URL of the novel main page")

    title: str = sa.Field(description="Title of the novel")
    authors: str | None = sa.Field(default=None, description="Comma-separated list of authors")
    synopsis: str | None = sa.Field(default=None, description="Brief synopsis or novel description")
    tags: list[str] = sa.Field(
        default=[], sa_type=sa.JSON, description="List of genre or thematic tags"
    )
    cover_url: str | None = sa.Field(
        default=None,
        description="Cover image URL",
    )

    mtl: bool = sa.Field(default=False, description="True if content is machine-translated")
    rtl: bool = sa.Field(
        default=False, description="True if text reads right-to-left (e.g. Arabic, Hebrew)"
    )
    manga: bool = sa.Field(default=False, description="True if this entry is a manga/manhua/comic")
    language: str | None = sa.Field(
        default=None,
        sa_column=sa.Column(sa.CHAR(2), index=True),
        description="ISO 639-1 two-letter language code (e.g. 'en', 'ja', 'zh')",
    )

    volume_count: int = sa.Field(
        default=0,
        description="Number of available volumes",
    )
    chapter_count: int = sa.Field(
        default=0,
        description="Number of available chapters",
    )

    popularity: int = sa.Field(
        default=0,
        index=True,
        sa_type=sa.BigInteger,
        description="Accumulated all-time reader visits folded in from scrubbed activity",
    )

    @computed_field  # type: ignore[misc]
    @property
    def cover_file(self) -> str:
        """Cover image file path"""
        return f"novels/{self.id}/cover.jpg"

    @computed_field  # type: ignore[misc]
    @property
    def cover_available(self) -> bool:
        """Whether the cover image file is available"""
        return ctx.files.exists(self.cover_file)


event.listen(
    sa.SQLModel.metadata.tables["novels"],
    "before_create",
    sa.DDL("CREATE EXTENSION IF NOT EXISTS pg_trgm").execute_if(dialect="postgresql"),
)


class NovelTranslation(BaseTable, table=True):
    __tablename__ = "novel_translations"  # type: ignore
    __table_args__ = (
        sa.UniqueConstraint("novel_id", "language"),
        sa.Index("ix_novel_translation_lookup", "novel_id", "language"),
    )

    novel_id: str = sa.Field(foreign_key="novels.id", ondelete="CASCADE")
    language: str = sa.Field(description="Target language code, e.g. 'fr'")

    title: str = sa.Field(description="Translated title of the novel")
    authors: str | None = sa.Field(default=None, description="Translated list of authors")
    synopsis: str | None = sa.Field(default=None, description="Translated synopsis or novel")


class NovelGlossary(BaseTable, table=True):
    __tablename__ = "novel_glossaries"  # type: ignore
    __table_args__ = (
        sa.UniqueConstraint("novel_id", "language"),
        sa.Index("ix_novel_glossary_lookup", "novel_id", "language"),
    )

    novel_id: str = sa.Field(foreign_key="novels.id", ondelete="CASCADE")
    language: str = sa.Field(description="Target language code, e.g. 'en'")
    terms: dict = sa.Field(
        default={},
        sa_type=sa.JSON,
        description="Source term -> chosen translation, grown across chapters",
    )
