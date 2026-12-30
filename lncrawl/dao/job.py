from pydantic import computed_field
import sqlmodel as sa

from ..context import ctx
from ..enums import JobPriority, JobStatus, JobType, LanguageCode
from ..utils.live_progress import find_progress
from ._base import BaseTable
from ._enum import IntEnumType

_LANGUAGE_CODES = frozenset(LanguageCode)

_IS_REQUEST = sa.text("parent_job_id IS NULL")

# As the queries write it on each of the two, or the index is not used
_IS_OPEN = sa.text("is_done IS false")
_IS_OPEN_SQLITE = sa.text("is_done IS 0")


class Job(BaseTable, table=True):
    __tablename__ = "jobs"  # type: ignore
    __table_args__ = (
        sa.Index("ix_jobs_is_done", "is_done"),
        sa.Index("ix_jobs_children", "parent_job_id", "created_at"),
        sa.Index(
            "ix_jobs_requests",
            "created_at",
            postgresql_where=_IS_REQUEST,
            sqlite_where=_IS_REQUEST,
        ),
        sa.Index(
            "ix_jobs_user_requests",
            "user_id",
            "created_at",
            postgresql_where=_IS_REQUEST,
            sqlite_where=_IS_REQUEST,
        ),
        sa.Index("ix_jobs_depends_on", "depends_on", "is_done"),
        sa.Index("ix_jobs_queue", "status", "type"),
        sa.Index(
            "ix_jobs_open_requests",
            "status",
            "user_id",
            postgresql_where=sa.and_(_IS_REQUEST, _IS_OPEN),
            sqlite_where=sa.and_(_IS_REQUEST, _IS_OPEN_SQLITE),
        ),
        sa.Index(
            "ix_jobs_open_steps",
            "request_id",
            "status",
            "type",
            postgresql_where=_IS_OPEN,
            sqlite_where=_IS_OPEN_SQLITE,
        ),
        sa.Index("ix_jobs_domain", "domain"),
    )

    user_id: str = sa.Field(
        foreign_key="users.id",
        ondelete="CASCADE",
    )
    parent_job_id: str | None = sa.Field(
        default=None,
        foreign_key="jobs.id",
        ondelete="CASCADE",
        nullable=True,
    )
    depends_on: str | None = sa.Field(
        default=None,
        foreign_key="jobs.id",
        ondelete="CASCADE",
        nullable=True,
    )
    request_id: str | None = sa.Field(
        default=None,
        nullable=True,
        description="The request that the job belongs to, which is the job itself when it is one",
    )

    type: JobType = sa.Field(
        sa_column=sa.Column(IntEnumType(JobType), nullable=False),
        description="The job type",
    )
    domain: str | None = sa.Field(
        default=None,
        nullable=True,
        description="Source domain for single-source crawl jobs; NULL = not throttled",
    )
    priority: JobPriority = sa.Field(
        default=JobPriority.LOW,
        sa_column=sa.Column(IntEnumType(JobPriority), nullable=False),
        description="The job priority",
    )
    status: JobStatus = sa.Field(
        default=JobStatus.PENDING,
        sa_column=sa.Column(IntEnumType(JobStatus), nullable=False),
        description="Current status",
    )
    is_done: bool = sa.Field(
        default=False,
        sa_type=sa.Boolean,
        description="Whether the job has completed",
    )
    error: str | None = sa.Field(
        default=None,
        sa_type=sa.Text,
        description="Error state in case of failure",
    )
    started_at: int | None = sa.Field(
        default=None,
        sa_type=sa.BigInteger,
        description="Job start time (UNIX ms)",
    )
    finished_at: int | None = sa.Field(
        default=None,
        sa_type=sa.BigInteger,
        description="Job finish time (UNIX ms)",
    )

    done: int = sa.Field(
        default=0,
        description="Total completed items",
    )
    failed: int = sa.Field(
        default=0,
        sa_column_kwargs={"server_default": sa.literal(0)},
        description="Total failed items",
    )
    total: int = sa.Field(
        default=1,
        description="Total items to complete",
    )

    @computed_field  # type: ignore[misc]
    @property
    def is_running(self) -> int:
        """Whether the job is currently running"""
        return self.status == JobStatus.RUNNING

    @computed_field  # type: ignore[misc]
    @property
    def is_pending(self) -> int:
        """Whether the job is currently pending"""
        return self.status == JobStatus.PENDING

    @computed_field  # type: ignore[misc]
    @property
    def progress(self) -> int:
        """Progress percetage (value is between 0 to 100)"""
        live = find_progress(self.id) if self.is_running else None
        return min(100, (100 * self.done + (live.percent if live else 0)) // self.total)

    @computed_field  # type: ignore[misc]
    @property
    def stage(self) -> str | None:
        """What the job is doing right now, or that it waits for its site"""
        live = find_progress(self.id) if self.is_running else None
        return live.message if live else ctx.scheduler.wait_reason(self)

    @computed_field  # type: ignore[misc]
    @property
    def job_title(self) -> str:
        # Require the URL only
        if self.type == JobType.NOVEL or self.type == JobType.FULL_NOVEL:
            return self.extra["url"]

        if self.type == JobType.NOVEL_BATCH or self.type == JobType.FULL_NOVEL_BATCH:
            urls = self.extra.get("urls") or []
            if len(urls) == 1:
                return urls[0]
            elif len(urls) > 1:
                return f"{urls[0]} & {len(urls) - 1} more"

        # Require the Novel Title
        novel_title = self.extra.get("novel_title") or ""
        if novel_title:
            novel_title = f'"{novel_title}" · '

        if self.type == JobType.VOLUME:
            volume_serial = self.extra.get("volume_serial") or ""
            if volume_serial:
                return f"{novel_title}Volume {volume_serial}"
            else:
                return f"{novel_title}Volume"

        if self.type == JobType.VOLUME_BATCH:
            ids = self.extra.get("volume_ids") or []
            return f"{novel_title}{len(ids)} Volumes"

        if self.type == JobType.CHAPTER:
            chapter_serial = self.extra.get("chapter_serial")
            if chapter_serial:
                return f"{novel_title}Chapter {chapter_serial}"
            else:
                return f"{novel_title}Chapter"

        if self.type == JobType.CHAPTER_BATCH:
            ids = self.extra.get("chapter_ids") or []
            return f"{novel_title}{len(ids)} Chapters"

        if self.type == JobType.IMAGE:
            return self.extra.get("url") or f"{novel_title}1 Image"

        if self.type == JobType.IMAGE_BATCH:
            ids = self.extra.get("image_ids") or []
            return f"{novel_title}{len(ids)} Images"

        if self.type == JobType.ARTIFACT:
            format = self.extra.get("format") or "Artifact"
            volume = self.extra.get("volume")
            if volume is not None:
                return f"{novel_title}Volume {volume} - {format}"
            return f"{novel_title}{format}"

        if self.type == JobType.ARTIFACT_BATCH:
            volumes = self.extra.get("volume_serials")
            if volumes:
                novel_title += f"{len(volumes)} volumes - "
            formats = self.extra.get("formats") or []
            if len(formats) <= 2:
                return f"{novel_title}{', '.join(formats)}"
            else:
                return f"{novel_title}{', '.join(formats[:2])} & {len(formats) - 2} more"

        if self.type == JobType.FETCH_MISSING:
            return f'Fetch Missing · "{self.extra["novel_title"]}"'

        if self.type == JobType.FETCH_LATEST:
            return f'Fetch Latest · "{self.extra["novel_title"]}"'

        if self.type == JobType.SEARCH_ALL_SOURCES:
            query = self.extra.get("query")
            return f"Search '{query}' → in all sources"

        if self.type == JobType.SEARCH_SOURCE:
            query = self.extra.get("query")
            domain = self.extra.get("domain")
            return f"Search '{query}' → {domain}"

        # Require Language for translation
        language = self.extra.get("language") or ""
        if language in _LANGUAGE_CODES:
            language = f" → {LanguageCode(language).name.title()}"

        if self.type == JobType.NOVEL_TRANSLATION or self.type == JobType.FULL_NOVEL_TRANSLATION:
            return f"Translate {novel_title[:-3]}{language}"

        if (
            self.type == JobType.NOVEL_TRANSLATION_BATCH
            or self.type == JobType.FULL_NOVEL_TRANSLATION_BATCH
        ):
            novel_ids = self.extra.get("novel_ids") or []
            return f"Translate {len(novel_ids)} novels{language}"

        if self.type == JobType.VOLUME_TRANSLATION:
            volume_serial = self.extra.get("volume_serial") or ""
            if volume_serial:
                return f"Translate {novel_title}Volume {volume_serial}{language}"
            else:
                return f"Translate {novel_title}Volume{language}"

        if self.type == JobType.VOLUME_TRANSLATION_BATCH:
            ids = self.extra.get("volume_ids") or []
            return f"Translate {novel_title}{len(ids)} Volumes{language}"

        if self.type == JobType.CHAPTER_TRANSLATION:
            chapter_serial = self.extra.get("chapter_serial")
            if chapter_serial:
                return f"Translate {novel_title}Chapter {chapter_serial}{language}"
            else:
                return f"Translate {novel_title}Chapter{language}"

        if self.type == JobType.CHAPTER_TRANSLATION_BATCH:
            ids = self.extra.get("chapter_ids") or []
            return f"Translate {novel_title}{len(ids)} Chapters{language}"

        return f"Job {self.id}"
