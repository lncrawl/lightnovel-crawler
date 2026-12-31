from __future__ import annotations

import builtins
from collections.abc import Callable, Iterable
import re
from typing import Any, TypeVar

from sqlalchemy.orm import aliased
import sqlmodel as sq
from sqlmodel import Session

from ...context import ctx
from ...dao import (
    ActivityType,
    Job,
    JobPriority,
    JobStatus,
    JobType,
    LanguageCode,
    OutputFormat,
    User,
    UserRole,
)
from ...exceptions import AbortedException, ServerErrors
from ...server.models import (
    Paginated,
    QueueGroup,
    QueueStatus,
    SourceFailure,
    SourceHealthItem,
)
from ...utils.time_utils import current_timestamp
from ...utils.url_tools import is_public
from .utils import select_ancestors, select_descendants

T = TypeVar("T")

# Job types that make HTTP requests to a single source domain in their own run().
# Only these are throttled to one running job per domain across the runner pool.
_DOMAIN_JOB_TYPES = frozenset(
    {
        JobType.NOVEL,
        JobType.FULL_NOVEL,
        JobType.CHAPTER,
        JobType.IMAGE,
        JobType.FETCH_MISSING,
        JobType.FETCH_LATEST,
        JobType.SEARCH_SOURCE,
    }
)

# Those that wait in the queue while their source is paused. The others have somebody waiting for
# the answer, or are one of hundreds in a search, so they fail with the reason instead.
_PATIENT_JOB_TYPES = frozenset({JobType.FULL_NOVEL, JobType.FETCH_MISSING, JobType.FETCH_LATEST})

# These too, but only as a part of another job.
_PATIENT_PART_TYPES = frozenset({JobType.CHAPTER, JobType.IMAGE})

# How long after a job for one chapter ended the reader gets that job rather than a new one.
_RETRY_AFTER = 5 * 60 * 1000

# Requests that one action of an administrator on many of them takes at a time.
_BULK_LIMIT = 500

# With fewer finished jobs, the share that failed says little about a source.
_ENOUGH_JOBS = 5

# Different texts of errors that are read to find the common ones of a source. Many, because one
# with an address in it has another text in each job.
_ERROR_TEXTS = 10_000

_ADDRESS = re.compile(r"https?://[^\s'\"<>)\]]+")

# What a job notes in `extra` about how it went, and not about what to do. All after `traceback`
# is from `diagnosis_extra`.
_OUTCOME_KEYS = frozenset(
    {
        "artifact_id",
        "email_sent",
        "retried_as",
        "traceback",
        "failure_kind",
        "failure_detail",
        "failure_url",
        "status_code",
        "is_permanent",
        "remedies",
        "blocking_layer",
        "blocking_layer_name",
        "reads",
        "stance",
    }
)


class JobService:
    # -------------------------------------------------------------------------
    #                               GET Jobs
    # -------------------------------------------------------------------------
    def list(
        self,
        offset: int = 0,
        limit: int = 20,
        *,
        user_id: str | None = None,
        job_type: JobType | None = None,
        priority: JobPriority | None = None,
        status: JobStatus | None = None,
        is_done: bool | None = None,
        parent_job_id: str | None = None,
    ) -> Paginated[Job]:
        with ctx.db.session() as sess:
            stmt = sq.select(Job)
            cnt = sq.select(sq.func.count()).select_from(Job)

            # Apply filters
            conditions: list[Any] = []
            if user_id is not None:
                conditions.append(Job.user_id == user_id)
            if job_type is not None:
                conditions.append(Job.type == job_type)
            if status is not None:
                conditions.append(Job.status == status)
            if is_done is not None:
                conditions.append(sq.col(Job.is_done).is_(is_done))
            if priority is not None:
                conditions.append(Job.priority == priority)
            if parent_job_id is not None:
                conditions.append(Job.parent_job_id == parent_job_id)
            else:
                conditions.append(sq.col(Job.parent_job_id).is_(None))

            if conditions:
                stmt = stmt.where(*conditions)
                cnt = cnt.where(*conditions)

            # Apply sorting
            if parent_job_id is not None:
                stmt = stmt.order_by(sq.asc(Job.created_at))
            else:
                stmt = stmt.order_by(sq.desc(Job.created_at))

            # Apply pagination
            stmt = stmt.offset(offset).limit(limit)

            total = sess.exec(cnt).one()
            items = sess.exec(stmt).all()

            return Paginated(
                total=total,
                offset=offset,
                limit=limit,
                items=list(items),
            )

    def get(self, job_id: str) -> Job:
        with ctx.db.session() as sess:
            job = sess.get(Job, job_id)
            if not job:
                raise ServerErrors.no_such_job
            return job

    def get_user_id(self, job_id: str) -> str | None:
        with ctx.db.session() as sess:
            stmt = sq.select(Job.user_id).where(Job.id == job_id)
            return sess.exec(stmt).first()

    def verify_access(self, user: User, job_id: str) -> str:
        user_id = self.get_user_id(job_id)
        if not user_id:
            raise ServerErrors.no_such_job
        if user_id != user.id and user.role != UserRole.ADMIN:
            raise ServerErrors.forbidden
        return user_id

    def get_children_ids(self, parent_job_id: str) -> builtins.list[str]:
        with ctx.db.session() as sess:
            stmt = sq.select(Job.id).where(Job.parent_job_id == parent_job_id)
            return list(sess.exec(stmt).all())

    def get_children(self, parent_job_id: str) -> builtins.list[Job]:
        with ctx.db.session() as sess:
            stmt = sq.select(Job).where(Job.parent_job_id == parent_job_id)
            return list(sess.exec(stmt).all())

    @staticmethod
    def _is_current():
        """A job that is unfinished, or that finished moments ago.

        The reader asks again until it has the text, so a job that just failed has to be found,
        or every question would start another one. An old one must not stand in for a new try.
        """
        return sq.or_(
            sq.col(Job.is_done).is_(False),
            sq.col(Job.finished_at) > current_timestamp() - _RETRY_AFTER,
        )

    def get_chapter_job(self, user_id: str, chapter_id: str) -> Job | None:
        with ctx.db.session() as sess:
            return sess.exec(
                sq.select(Job)
                .where(
                    Job.user_id == user_id,
                    Job.type == JobType.CHAPTER,
                    sq.col(Job.parent_job_id).is_(None),
                    Job.extra["chapter_id"].as_string() == chapter_id,
                    self._is_current(),
                )
                .order_by(sq.desc(Job.created_at))
                .limit(1)
            ).first()

    def get_chapter_translation_job(
        self, user_id: str, chapter_id: str, language: LanguageCode
    ) -> Job | None:
        with ctx.db.session() as sess:
            return sess.exec(
                sq.select(Job)
                .where(
                    Job.user_id == user_id,
                    Job.type == JobType.CHAPTER_TRANSLATION,
                    sq.col(Job.parent_job_id).is_(None),
                    Job.extra["chapter_id"].as_string() == chapter_id,
                    Job.extra["language"].as_string() == language,
                    self._is_current(),
                )
                .order_by(sq.desc(Job.created_at))
                .limit(1)
            ).first()

    def get_ancestor_ids(self, job_id: str) -> builtins.list[str]:
        """The job itself, and every job above it."""
        with ctx.db.session() as sess:
            ids = sess.exec(select_ancestors(job_id, inclusive=True)).all()
            return [id for id in ids if id]

    def get_root(self, job_id: str) -> Job | None:
        with ctx.db.session() as sess:
            return sess.scalar(
                sq.select(Job)
                .where(sq.col(Job.parent_job_id).is_(None))
                .where(sq.col(Job.id).in_(select_ancestors(job_id)))
                .limit(1)
            )

    # -------------------------------------------------------------------------
    #                              CREATE Jobs
    # -------------------------------------------------------------------------
    def fetch_novel(
        self,
        user: User,
        url: str,
        *,
        full: bool = False,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        domain = ctx.sources.get_domain(url)
        # A known source vouches for its host. Without one, any user could have the server read a
        # page that only the server can reach.
        if ctx.sources.find_source(domain) is None and not is_public(url):
            raise ServerErrors.invalid_url.with_extra(f"{domain} is not a public address")
        data.update({"url": url})
        novel = ctx.novels.find_by_url(url)
        if novel:
            data["novel_id"] = novel.id
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.FULL_NOVEL if full else JobType.NOVEL,
        )

    def refuse_novel(
        self,
        user: User,
        url: str,
        error: str,
        *,
        full: bool = False,
        parent_id: str,
    ) -> Job:
        """Record a novel of a batch that `fetch_novel` does not take, as a job that failed."""
        return self._create(
            user=user,
            data={"url": url},
            parent_id=parent_id,
            type=JobType.FULL_NOVEL if full else JobType.NOVEL,
            error=error,
        )

    def fetch_many_novels(
        self,
        user: User,
        *urls: str,
        full: bool = False,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data.update({"urls": list(dict.fromkeys(urls))})
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.FULL_NOVEL_BATCH if full else JobType.NOVEL_BATCH,
        )

    def fetch_volume(
        self,
        user: User,
        volume_id: str,
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        volume = ctx.volumes.get(volume_id)
        data.update(
            {
                "volume_id": volume_id,
                "volume_serial": volume.serial,
            }
        )
        if not data.get("novel_title"):
            novel = ctx.novels.get(volume.novel_id)
            data.update(
                {
                    "novel_id": novel.id,
                    "novel_title": novel.title,
                }
            )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.VOLUME,
        )

    def fetch_many_volumes(
        self,
        user: User,
        *volume_ids: str,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data.update(
            {
                "volume_ids": volume_ids,
            }
        )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.VOLUME_BATCH,
        )

    def fetch_chapter(
        self,
        user: User,
        chapter_id: str,
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        chapter = ctx.chapters.get(chapter_id)
        data.update(
            {
                "chapter_id": chapter_id,
                "chapter_serial": chapter.serial,
            }
        )
        if not data.get("novel_title"):
            novel = ctx.novels.get(chapter.novel_id)
            data.update(
                {
                    "novel_id": novel.id,
                    "novel_title": novel.title,
                }
            )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.CHAPTER,
        )

    def fetch_many_chapters(
        self,
        user: User,
        *chapter_ids: str,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data.update(
            {
                "chapter_ids": chapter_ids,
            }
        )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.CHAPTER_BATCH,
        )

    def translate_chapter(
        self,
        user: User,
        chapter_id: str,
        language: LanguageCode,
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        chapter = ctx.chapters.get(chapter_id)
        data.update(
            {
                "chapter_id": chapter_id,
                "chapter_serial": chapter.serial,
                "language": language,
            }
        )
        if not data.get("novel_title"):
            novel = ctx.novels.get(chapter.novel_id)
            data.update(
                {
                    "novel_id": novel.id,
                    "novel_title": novel.title,
                }
            )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.CHAPTER_TRANSLATION,
        )

    def translate_many_chapters(
        self,
        user: User,
        *chapter_ids: str,
        language: LanguageCode,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data.update(
            {
                "chapter_ids": list(chapter_ids),
                "language": language,
            }
        )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.CHAPTER_TRANSLATION_BATCH,
        )

    def translate_novel(
        self,
        user: User,
        novel_id: str,
        language: LanguageCode,
        *,
        full: bool = False,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        novel = ctx.novels.get(novel_id)
        data.update(
            {
                "novel_id": novel_id,
                "novel_title": novel.title,
                "language": language,
            }
        )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.FULL_NOVEL_TRANSLATION if full else JobType.NOVEL_TRANSLATION,
        )

    def translate_many_novels(
        self,
        user: User,
        *novel_ids: str,
        language: LanguageCode,
        full: bool = False,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data.update(
            {
                "novel_ids": list(novel_ids),
                "language": language,
            }
        )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.FULL_NOVEL_TRANSLATION_BATCH if full else JobType.NOVEL_TRANSLATION_BATCH,
        )

    def translate_volume(
        self,
        user: User,
        volume_id: str,
        language: LanguageCode,
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        volume = ctx.volumes.get(volume_id)
        data.update(
            {
                "volume_id": volume_id,
                "volume_serial": volume.serial,
                "language": language,
            }
        )
        if not data.get("novel_title"):
            novel = ctx.novels.get(volume.novel_id)
            data.update(
                {
                    "novel_id": novel.id,
                    "novel_title": novel.title,
                }
            )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.VOLUME_TRANSLATION,
        )

    def translate_many_volumes(
        self,
        user: User,
        *volume_ids: str,
        language: LanguageCode,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data.update(
            {
                "volume_ids": list(volume_ids),
                "language": language,
            }
        )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.VOLUME_TRANSLATION_BATCH,
        )

    def fetch_image(
        self,
        user: User,
        image_id: str,
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        image = ctx.images.get(image_id)
        data.update(
            {
                "image_id": image_id,
                "url": image.url,
            }
        )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.IMAGE,
        )

    def fetch_many_images(
        self,
        user: User,
        *image_ids: str,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data.update(
            {
                "image_ids": image_ids,
            }
        )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.IMAGE_BATCH,
        )

    def make_artifact(
        self,
        user: User,
        novel_id: str,
        format: OutputFormat,
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        language: LanguageCode | None = None,
        volume: int | None = None,
        **data: Any,
    ) -> Job:
        data.update(
            {
                "novel_id": novel_id,
                "format": format,
                "language": language,
                "volume": volume,
            }
        )
        if not data.get("novel_title"):
            novel = ctx.novels.get(novel_id)
            data.update(
                {
                    "novel_title": novel.title,
                }
            )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.ARTIFACT,
        )

    def make_many_artifacts(
        self,
        user: User,
        novel_id: str,
        *formats: OutputFormat,
        parent_id: str | None = None,
        depends_on: str | None = None,
        language: LanguageCode | None = None,
        volume: int | None = None,
        **data: Any,
    ) -> Job:
        data.update(
            {
                "novel_id": novel_id,
                "formats": formats,
                "language": language,
                "volume": volume,
            }
        )
        if not data.get("novel_title"):
            novel = ctx.novels.get(novel_id)
            data.update(
                {
                    "novel_title": novel.title,
                }
            )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.ARTIFACT_BATCH,
        )

    def fetch_missing_chapters(
        self,
        user: User,
        novel_id: str,
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        novel = ctx.novels.get(novel_id)
        data.update(
            {
                "novel_id": novel_id,
                "novel_title": novel.title,
            }
        )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.FETCH_MISSING,
        )

    def fetch_latest(
        self,
        user: User,
        novel_id: str,
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        novel = ctx.novels.get(novel_id)
        data.update(
            {
                "novel_id": novel_id,
                "novel_title": novel.title,
            }
        )
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.FETCH_LATEST,
        )

    def search_all_sources(
        self,
        user: User,
        query: str,
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data["search_results"] = []
        data["query"] = str(query).strip().casefold()
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.SEARCH_ALL_SOURCES,
        )

    def search_single_source(
        self,
        user: User,
        query: str,
        domain: str,
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data["domain"] = domain
        data["search_results"] = []
        data["query"] = str(query).strip().casefold()
        source = ctx.sources.get_source(domain)
        if not source.can_search:
            raise ServerErrors.search_not_supported.with_extra(domain)
        data["url"] = source.url
        return self._create(
            user=user,
            data=data,
            parent_id=parent_id,
            depends_on=depends_on,
            type=JobType.SEARCH_SOURCE,
        )

    # -------------------------------------------------------------------------
    #                              DELETE Jobs
    # -------------------------------------------------------------------------
    def delete(self, job_id: str) -> None:
        """Delete a job and everything under it."""
        self.let_go(select_descendants(job_id, True))
        with ctx.db.session() as sess:
            self._lock_parents(sess, job_id)
            result = sess.exec(
                sq.select(Job.is_done, Job.done, Job.total, Job.failed).where(Job.id == job_id)
            ).first()
            if not result:
                return
            is_done, done, total, failed = result
            if is_done:
                # A canceled job keeps what it had done, but counts in full on the ones above it
                done = total

            self._update_up(
                sess,
                job_id=job_id,
                done=Job.done - done,
                total=Job.total - total,
                failed=Job.failed - failed,
            )

            sa_deps = select_descendants(job_id, True)
            sess.exec(sq.delete(Job).where(sq.col(Job.id).in_(sa_deps)))

            sess.commit()

    def let_go(self, job_ids: Any) -> None:
        """Keep the jobs that depend on one of *job_ids*, a query, from being deleted with it.

        One that is not finished cannot go on without it, and is canceled.
        """
        outside = [
            sq.col(Job.depends_on).in_(job_ids),
            sq.col(Job.id).not_in(job_ids),
        ]
        with ctx.db.session() as sess:
            waiting = sess.exec(
                sq.select(Job.id).where(
                    *outside,
                    sq.col(Job.is_done).is_(False),
                ),
            ).all()
        for id in waiting:
            self.cancel(id, "the deletion of the job that it depends on")
            ctx.scheduler.stop_job(id)

        with ctx.db.session() as sess:
            sess.exec(
                sq.update(Job).where(*outside).values(depends_on=None),
            )
            sess.commit()

    def delete_many(
        self,
        *,
        user_id: str | None = None,
        domain: str | None = None,
        job_type: JobType | None = None,
        status: JobStatus | None = None,
    ) -> int:
        """Delete the finished requests that match, with everything under them.

        At most `_BULK_LIMIT` at a time, the oldest first. Returns how many were deleted.
        """
        conditions = self._requests_of(user_id, domain, job_type)
        conditions.append(sq.col(Job.is_done).is_(True))
        if status is not None:
            conditions.append(Job.status == status)

        with ctx.db.session() as sess:
            job_ids = sess.exec(
                sq.select(Job.id)
                .where(*conditions)
                .order_by(sq.asc(Job.created_at))
                .limit(_BULK_LIMIT)
            ).all()
        for job_id in job_ids:
            self.delete(job_id)
        return len(job_ids)

    @staticmethod
    def _requests_of(
        user_id: str | None,
        domain: str | None,
        job_type: JobType | None,
    ) -> builtins.list[Any]:
        """Conditions for the requests of a user, a source and a type. None matches any."""
        conditions: list[Any] = [sq.col(Job.parent_job_id).is_(None)]
        if user_id is not None:
            conditions.append(Job.user_id == user_id)
        if domain is not None:
            conditions.append(Job.domain == domain)
        if job_type is not None:
            conditions.append(Job.type == job_type)
        return conditions

    # -------------------------------------------------------------------------
    #                              CANCEL Jobs
    # -------------------------------------------------------------------------

    def cancel(self, job_id: str, who: str = "admin") -> None:
        """Stop a job and everything under it. It keeps the counts it had until then.

        The jobs above it count what is left as done, or they would never end. It is not counted
        as failed anywhere: nothing went wrong with it. A job that ended already stays as it is.
        """
        with ctx.db.session() as sess:
            if self._is_over(sess, job_id):
                return
            pending = self._count_pending(sess, job_id)
            self._update_up(sess, job_id, done=Job.done + pending)
            self._cancel_down(sess, job_id, True)
            self._update(
                sess,
                job_id,
                error=f"Canceled by {who}",
                status=JobStatus.CANCELED,
            )
            sess.commit()
            job = sess.get_one(Job, job_id)

        ctx.job_notifier.notify(ctx.users.get(job.user_id), job)

    def cancel_many(
        self,
        *,
        user_id: str | None = None,
        domain: str | None = None,
        job_type: JobType | None = None,
    ) -> int:
        """Cancel the unfinished requests that match, at most `_BULK_LIMIT` at a time."""
        conditions = self._requests_of(user_id, domain, job_type)
        conditions.append(sq.col(Job.is_done).is_(False))
        with ctx.db.session() as sess:
            job_ids = sess.exec(
                sq.select(Job.id)
                .where(*conditions)
                .order_by(sq.asc(Job.created_at))
                .limit(_BULK_LIMIT)
            ).all()
        for job_id in job_ids:
            # In this order, or a worker that picks the job up in between is never told to stop
            self.cancel(job_id, "admin")
            ctx.scheduler.stop_job(job_id)
        return len(job_ids)

    # -------------------------------------------------------------------------
    #                           Retry and reorder
    # -------------------------------------------------------------------------

    @staticmethod
    def _failed_lately(hours: int) -> builtins.list[Any]:
        """Conditions for what failed in the last *hours* and was not tried again since."""
        return [
            Job.status == JobStatus.FAILED,
            sq.col(Job.finished_at) > current_timestamp() - hours * 3600 * 1000,
            Job.extra["retried_as"].as_string().is_(None),
        ]

    def retry_failed(
        self,
        *,
        user_id: str | None = None,
        domain: str | None = None,
        job_type: JobType | None = None,
        hours: int = 24,
    ) -> int:
        """Make the failed requests that match again, each for the user who made it.

        The limit of a tier on open requests does not hold them back, as an administrator
        asked for them. A request notes the one that replaced it, and is not taken twice.
        """
        conditions = [*self._requests_of(user_id, domain, job_type), *self._failed_lately(hours)]
        with ctx.db.session() as sess:
            rows = sess.exec(
                sq.select(Job, User)
                .join(User, sq.col(User.id) == sq.col(Job.user_id))
                .where(*conditions)
                .order_by(sq.asc(Job.created_at))
                .limit(_BULK_LIMIT)
            ).all()

        for job, user in rows:
            created = self.replay(user, job, unlimited=True)
            self.update_extra(job.id, {"retried_as": created.id})
        return len(rows)

    def replay(self, user: User, job: Job, *, unlimited: bool = False) -> Job:
        """Make a request again for *user*, without what the old one noted about how it went."""
        data = {key: value for key, value in job.extra.items() if key not in _OUTCOME_KEYS}
        if "search_results" in data:
            data["search_results"] = []
        return self._create(
            user=user,
            data=data,
            type=job.type,
            depends_on=job.depends_on,
            unlimited=unlimited,
        )

    def set_priority(self, job_id: str, priority: JobPriority) -> Job:
        """Give a request and everything under it another priority."""
        with ctx.db.session() as sess:
            self._lock_parents(sess, job_id)
            sess.exec(
                sq.update(Job)
                .where(sq.col(Job.id).in_(select_descendants(job_id, True)))
                .where(sq.col(Job.is_done).is_(False))
                .values(priority=priority, updated_at=Job.updated_at)
            )
            sess.commit()
        return self.get(job_id)

    # -------------------------------------------------------------------------
    #                               Overview
    # -------------------------------------------------------------------------

    def summary(self, hours: int = 24, limit: int = 20) -> QueueStatus:
        """What waits and what failed lately, as a whole and by user, source and type."""
        is_request = sq.col(Job.parent_job_id).is_(None)
        is_open = sq.col(Job.is_done).is_(False)
        failed_lately = sq.and_(*self._failed_lately(hours))

        def count(condition: Any) -> Any:
            return sq.func.coalesce(sq.func.sum(sq.case((condition, 1), else_=0)), 0)

        opened, failed = count(is_open), count(failed_lately)

        def groups(column: Any) -> builtins.list[tuple[Any, int, int]]:
            rows = sess.exec(
                sq.select(column, opened, failed)
                .where(is_request, sq.or_(is_open, failed_lately), sq.col(column).is_not(None))
                .group_by(column)
                .order_by(sq.desc(opened), sq.desc(failed))
                .limit(limit)
            ).all()
            return [(key, int(a), int(b)) for key, a, b in rows]

        with ctx.db.session() as sess:
            pending, active, total_failed = sess.exec(
                sq.select(
                    count(sq.and_(is_open, Job.status == JobStatus.PENDING)),
                    count(sq.and_(is_open, Job.status != JobStatus.PENDING)),
                    failed,
                ).where(is_request, sq.or_(is_open, failed_lately))
            ).one()
            by_user = groups(Job.user_id)
            by_domain = groups(Job.domain)
            by_type = groups(Job.type)
            users = sess.exec(
                sq.select(User.id, User.name, User.email).where(
                    sq.col(User.id).in_([key for key, _, _ in by_user])
                )
            ).all()

        names = {id: (name or email, email) for id, name, email in users}
        return QueueStatus(
            running=ctx.scheduler.running,
            paused=ctx.scheduler.paused,
            held=ctx.scheduler.held,
            pending=int(pending),
            active=int(active),
            failed=int(total_failed),
            hours=hours,
            by_user=[
                QueueGroup(
                    key=key,
                    label=names.get(key, (key, None))[0],
                    detail=names.get(key, (key, None))[1],
                    open=a,
                    failed=b,
                )
                for key, a, b in by_user
            ],
            by_domain=[QueueGroup(key=key, label=key, open=a, failed=b) for key, a, b in by_domain],
            by_type=[
                QueueGroup(
                    key=str(int(key)),
                    label=JobType(key).name.replace("_", " ").title(),
                    open=a,
                    failed=b,
                )
                for key, a, b in by_type
            ],
        )

    def source_health(
        self, days: int = 7, domain: str | None = None
    ) -> builtins.list[SourceHealthItem]:
        """How the jobs of each source ended in the last *days*, the worst first.

        A source with few jobs comes after the others, so that a single failure is not at the top.
        One that is turned off here is always listed, or it could not be turned on again.
        With a *domain*, only that one is, whether it has any jobs or not.
        """
        ctx.sources.ensure_load()
        wanted = sq.col(Job.domain).is_not(None) if domain is None else Job.domain == domain

        with ctx.db.session() as sess:
            rows = sess.exec(
                sq.select(Job.domain, Job.status, sq.func.count(), sq.func.max(Job.finished_at))
                .where(wanted, *self._tried_since(days))
                .group_by(sq.col(Job.domain), sq.col(Job.status))
            ).all()

        tally = ctx.health.tally()
        items: dict[str, SourceHealthItem] = {}
        if domain is not None:
            items[domain] = SourceHealthItem(domain=domain)
        for host, status, count, last_at in rows:
            if not host:
                continue
            item = items.setdefault(host, SourceHealthItem(domain=host))
            if status == JobStatus.SUCCESS:
                item.success = count
            elif status == JobStatus.FAILED:
                item.failed = count
                item.last_failed_at = last_at
        for source in ctx.sources.list(include_rejected=True):
            if source.disabled_here and domain is None:
                items.setdefault(source.domain, SourceHealthItem(domain=source.domain))
            item = items.get(source.domain)
            if item is not None:
                item.is_known = True
                item.is_local = source.is_local
                item.is_disabled = source.is_disabled
                item.disabled_here = source.disabled_here
                item.disable_reason = source.disable_reason
        for item in items.values():
            item.reasons = tally.get(item.domain, {})
            left = ctx.pauses.left(item.domain)
            if left:
                item.paused_until = current_timestamp() + round(left * 1000)

        def badness(item: SourceHealthItem) -> tuple[bool, float, int]:
            total = item.success + item.failed
            return total >= _ENOUGH_JOBS, item.failed / total if total else 0, item.failed

        by_name = sorted(items.values(), key=lambda item: item.domain)
        return sorted(by_name, key=badness, reverse=True)

    def source_errors(
        self, domain: str, days: int = 7, limit: int = 10
    ) -> builtins.list[SourceFailure]:
        """The most common errors of *domain* in the last *days*.

        The address differs in each job, so errors that differ in nothing else count as one.
        """
        amount = sq.func.count()
        with ctx.db.session() as sess:
            rows = sess.exec(
                sq.select(Job.error, amount, sq.func.max(Job.finished_at), sq.func.max(Job.id))
                .where(
                    Job.domain == domain,
                    Job.status == JobStatus.FAILED,
                    *self._tried_since(days),
                )
                .group_by(sq.col(Job.error))
                .order_by(sq.desc(amount))
                .limit(_ERROR_TEXTS)
            ).all()

        found: dict[str, SourceFailure] = {}
        for error, count, finished_at, job_id in rows:
            last_at = finished_at or 0
            message = _ADDRESS.sub("(address)", error or "").strip() or "No error was recorded"
            known = found.get(message)
            if known is None:
                found[message] = SourceFailure(
                    message=message, count=count, last_at=last_at, job_id=job_id
                )
                continue
            known.count += count
            if last_at > known.last_at:
                known.last_at, known.job_id = last_at, job_id
        return sorted(found.values(), key=lambda item: item.count, reverse=True)[:limit]

    def _tried_since(self, days: int) -> tuple[Any, ...]:
        """The jobs of the last *days* whose end says something about their source.

        Most canceled ones never started. A search of all sources asks each of them, wanted or
        not, and one that finds nothing still succeeds.
        """
        since = current_timestamp() - days * 24 * 60 * 60 * 1000
        return (
            sq.col(Job.status).in_([JobStatus.SUCCESS, JobStatus.FAILED]),
            sq.col(Job.finished_at) >= since,
            sq.or_(Job.type != JobType.SEARCH_SOURCE, sq.col(Job.parent_job_id).is_(None)),
        )

    # -------------------------------------------------------------------------
    #                            Internal Methods
    # -------------------------------------------------------------------------
    def _get_active_job_count(
        self,
        sess: Session,
        user_id: str,
        types: builtins.list[JobType] | None = None,
    ):
        stmt = sq.select(sq.func.count())
        stmt = stmt.select_from(Job)
        stmt = stmt.where(
            Job.user_id == user_id,
            sq.col(Job.is_done).is_(False),
            sq.col(Job.parent_job_id).is_(None),
        )
        if types:
            stmt = stmt.where(sq.col(Job.type).in_(types))
        return sess.scalar(stmt) or 0

    def _ensure_user_access_limit(self, sess: Session, user: User):
        limit = ctx.tier.max_active_jobs(user)
        if limit is not None:
            active = self._get_active_job_count(sess, user.id)
            if active >= limit:
                raise ctx.tier.job_limit_reached(user, active)

        search_limit = ctx.tier.max_active_search_jobs(user)
        if search_limit is not None:
            active = self._get_active_job_count(
                sess,
                user.id,
                types=[
                    JobType.SEARCH_SOURCE,
                    JobType.SEARCH_ALL_SOURCES,
                ],
            )
            if active >= search_limit:
                raise ctx.tier.search_job_limit_reached(user, active)

    def _resolve_domain(self, type: JobType, data: dict) -> str | None:
        """Resolve the single source domain for throttled crawl jobs (else None)."""
        if type not in _DOMAIN_JOB_TYPES:
            return None
        try:
            domain = data.get("domain")
            if domain:
                return domain
            url = data.get("url")
            if url:
                return ctx.sources.get_domain(url)
            novel_id = data.get("novel_id")
            if not novel_id and data.get("chapter_id"):
                novel_id = ctx.chapters.get(data["chapter_id"]).novel_id
            if novel_id:
                return ctx.novels.get(novel_id).domain
        except Exception:
            return None
        return None

    def _create(
        self,
        user: User,
        type: JobType,
        data: dict,
        parent_id: str | None = None,
        depends_on: str | None = None,
        error: str | None = None,
        unlimited: bool = False,
    ) -> Job:
        with ctx.db.session() as sess:
            priority: int | None = None
            if parent_id is None:
                if not unlimited:
                    self._ensure_user_access_limit(sess, user)
            else:
                # Not the one of the tier: an administrator may have given the request another
                priority = sess.exec(sq.select(Job.priority).where(Job.id == parent_id)).first()

            job = Job(
                type=type,
                extra=data,
                user_id=user.id,
                depends_on=depends_on,
                parent_job_id=parent_id,
                priority=ctx.tier.job_priority(user) if priority is None else JobPriority(priority),
                domain=self._resolve_domain(type, data),
            )
            if parent_id is not None and self._is_over(sess, parent_id):
                raise AbortedException()  # canceled or deleted while its worker adds jobs to it
            sess.add(job)

            self._update_up(
                sess,
                job.id,
                total=Job.total + 1,
            )

            if error is not None:
                # In the same commit, or a worker could run what was just refused.
                self._fail(sess, job.id, error)

            sess.commit()
            sess.refresh(job)

        if parent_id is None:
            ctx.activity.record(user.id, ActivityType.REQUEST, job.id)
        return job

    def _pending(
        self,
        artifact: bool,
        *,
        held_ids: Iterable[str] = (),
        busy_users: Iterable[str] = (),
        busy_domains: Iterable[str] = (),
        paused_domains: Iterable[str] = (),
    ) -> Job | None:
        """The job to run next, or None.

        The highest priority goes first. Of the low one, a user with nothing running goes before
        *busy_users*. Then the oldest, so that long requests finish one after the other and not
        all late. Of *paused_domains* only a job that cannot wait is taken, to be refused.

        Every runner waits for this query, so it has to stay fast with thousands of open jobs
        among many more that are finished.
        """
        dependency = aliased(Job)
        dependency_is_done = (
            sq.exists(1)
            .where(sq.col(dependency.id) == Job.depends_on)
            .where(sq.col(dependency.is_done).is_(True))
        )

        # A running job that nobody holds was interrupted by a restart. Its own step is still
        # to do as long as everything counted so far came from its children.
        child = aliased(Job)
        settled_by_children = (
            sq.select(
                sq.func.coalesce(
                    sq.func.sum(
                        sq.case((sq.col(child.is_done).is_(True), child.total), else_=child.done)
                    ),
                    0,
                )
            )
            .where(child.parent_job_id == Job.id)
            .correlate(Job)
            .scalar_subquery()
        )
        is_interrupted = sq.and_(
            Job.status == JobStatus.RUNNING,
            sq.col(Job.done) <= settled_by_children,
        )
        must_wait = sq.and_(
            Job.priority == JobPriority.LOW,
            sq.col(Job.user_id).in_(list(busy_users)),
        )

        stmt = (
            sq.select(Job)
            .where(
                sq.col(Job.is_done).is_(False),
                (Job.type == JobType.ARTIFACT) if artifact else (Job.type != JobType.ARTIFACT),
                sq.col(Job.id).not_in(list(held_ids)),
                sq.or_(
                    sq.col(Job.domain).is_(None),
                    sq.col(Job.domain).not_in(list(busy_domains)),
                ),
                sq.or_(Job.status == JobStatus.PENDING, is_interrupted),
                sq.or_(sq.col(Job.depends_on).is_(None), dependency_is_done),
            )
            .order_by(
                sq.desc(Job.priority),
                sq.case((must_wait, 1), else_=0),
                sq.asc(Job.updated_at),
            )
            .limit(1)
        )
        paused = list(paused_domains)
        if paused:
            is_patient = sq.or_(
                sq.col(Job.type).in_(_PATIENT_JOB_TYPES),
                sq.and_(
                    sq.col(Job.type).in_(_PATIENT_PART_TYPES),
                    sq.col(Job.parent_job_id).is_not(None),
                ),
            )
            stmt = stmt.where(
                sq.or_(
                    sq.col(Job.domain).is_(None),
                    sq.col(Job.domain).not_in(paused),
                    sq.not_(is_patient),
                )
            )
        with ctx.db.session() as sess:
            return sess.exec(stmt).first()

    @staticmethod
    def can_wait(job: Job) -> bool:
        """Whether the job stays in the queue while its source is paused, as `_pending` sees it."""
        return job.type in _PATIENT_JOB_TYPES or (
            job.type in _PATIENT_PART_TYPES and job.parent_job_id is not None
        )

    def _update(self, sess: Session, job_id: str, **values) -> None:
        sess.exec(
            sq.update(Job)
            .where(
                sq.col(Job.id) == job_id,
            )
            .values(**values)
        )

    def _lock(self, sess: Session, job_id: str) -> None:
        """Let no other thread write to the job until the transaction of *sess* ends.

        It sets a column to the value that it has. SQLite has no `SELECT ... FOR UPDATE`, but an
        update holds the row, or there the whole file, in every database.
        """
        self._update(sess, job_id, error=Job.error)

    def _lock_parents(self, sess: Session, job_id: str) -> None:
        """Lock the topmost parent, or the job if it has none, before changing counts under it.

        A finished step updates the jobs above it, and a cancel the jobs below. Without one lock
        that both take first, each could hold a row that the other waits for.
        """
        sess.exec(
            sq.update(Job)
            .where(
                sq.col(Job.parent_job_id).is_(None),
                sq.col(Job.id).in_(select_ancestors(job_id, inclusive=True)),
            )
            .values(error=Job.error)
        )

    def _update_up(
        self,
        sess: Session,
        job_id: str,
        done=Job.done,
        total=Job.total,
        failed=Job.failed,
        inclusive: bool = False,
    ) -> None:
        now = current_timestamp()

        sa_done = done
        sa_total = total
        sa_failed = failed
        sa_is_done = sa_done == sa_total

        # A parent that ran to the end is complete even when some children
        # failed: `failed` carries the count. Only its own error fails it.
        sa_status = sq.case(
            (sa_is_done, JobStatus.SUCCESS),
            else_=Job.status,
        )
        sa_started_at = sq.case(
            (sq.and_(sa_is_done, sq.col(Job.started_at).is_(None)), now),
            else_=Job.started_at,
        )
        sa_finished_at = sq.case(
            (sq.and_(sa_is_done, sq.col(Job.finished_at).is_(None)), now),
            else_=Job.finished_at,
        )

        sa_pars = select_ancestors(job_id, inclusive)
        sess.exec(
            sq.update(Job)
            .where(sq.col(Job.id).in_(sa_pars))
            .where(sq.col(Job.is_done).is_(False))
            .values(
                done=sa_done,
                total=sa_total,
                failed=sa_failed,
                status=sa_status,
                is_done=sa_is_done,
                started_at=sa_started_at,
                finished_at=sa_finished_at,
            )
        )

    def _cancel_down(self, sess: Session, job_id: str, inclusive=False) -> None:
        now = current_timestamp()
        sa_deps = select_descendants(job_id, inclusive)
        sess.exec(
            sq.update(Job)
            .where(
                sq.col(Job.id).in_(sa_deps),
                sq.col(Job.is_done).is_(False),
            )
            .values(
                is_done=True,
                status=JobStatus.CANCELED,
                error="Canceled by one of the parent",
                started_at=sq.func.coalesce(Job.started_at, now),
                finished_at=sq.func.coalesce(Job.finished_at, now),
            )
        )

    def _is_over(self, sess: Session, job_id: str) -> bool:
        """Whether the job is settled or deleted, and with it its share of every ancestor's count.

        A job that was canceled or closed by a failed parent can still be in a worker's hands.
        What it reports when it ends has been counted, so it must not be counted again.
        """
        self._lock_parents(sess, job_id)  # so that two that end the job do not both see it open
        return sess.exec(sq.select(Job.is_done).where(Job.id == job_id)).first() is not False

    def _start(self, sess: Session, job_id: str, now: int) -> bool:
        """Mark the job running, unless it is settled or deleted already.

        It can be canceled after a worker picked it up and before it gets here. The check is part
        of the update, so a cancel cannot come between the two and be written over.
        """
        result = sess.exec(
            sq.update(Job)
            .where(
                sq.col(Job.id) == job_id,
                sq.col(Job.is_done).is_(False),
            )
            .values(started_at=now, status=JobStatus.RUNNING)
        )
        return result.rowcount > 0

    def _increment_up(self, sess: Session, job_id: str, step: int = 1) -> None:
        if self._is_over(sess, job_id):
            return
        self._update_up(
            sess,
            job_id=job_id,
            inclusive=True,
            done=Job.done + step,
        )

    def _count_pending(self, sess: Session, job_id: str) -> int:
        return sess.exec(sq.select(Job.total - Job.done).where(Job.id == job_id)).one()

    def _success(self, sess: Session, job_id: str) -> None:
        if self._is_over(sess, job_id):
            return
        pending = self._count_pending(sess, job_id)
        self._increment_up(sess, job_id, pending)

    def _fail(
        self,
        sess: Session,
        job_id: str,
        reason: str,
        extra: dict | None = None,
    ) -> None:
        if self._is_over(sess, job_id):
            return
        pending = self._count_pending(sess, job_id)
        self._update_up(
            sess,
            job_id=job_id,
            inclusive=True,
            done=Job.done + pending,
            failed=Job.failed + pending,
        )
        # Everything still open under it was just counted as failed, so none of it may run:
        # each would be counted once more on the ancestors when it ended.
        self._cancel_down(sess, job_id)
        self._update(
            sess,
            job_id,
            error=reason,
            status=JobStatus.FAILED,
            extra=self._get_extra(sess, job_id, extra),
        )

    def _get_extra(
        self,
        sess: Session,
        job_id: str,
        updates: dict | Callable[[dict], None] | None,
    ) -> dict:
        self._lock(sess, job_id)
        current = sess.scalar(
            sq.select(Job.extra).where(Job.id == job_id),
        )

        extra = dict(current or {})
        if callable(updates):
            updates(extra)
        elif updates:
            extra.update(updates)

        return extra

    def cancel_if_dangling(self, job: Job) -> bool:
        root = self.get_root(job.id)
        if root and not root.is_done:
            return False

        self.cancel(job.id)
        if root:
            # Only what is under it: the root is settled, and keeps who canceled it
            with ctx.db.session() as sess:
                self._lock(sess, root.id)
                self._cancel_down(sess, root.id)
                sess.commit()

        return True

    def update_extra(
        self,
        job: Job | str,
        updates: dict | Callable[[dict], None],
    ) -> None:
        with ctx.db.session() as sess:
            job_id = job.id if isinstance(job, Job) else job
            extra = self._get_extra(sess, job_id, updates)
            sess.exec(sq.update(Job).where(sq.col(Job.id) == job_id).values(extra=extra))
            sess.commit()
            if isinstance(job, Job):
                job.extra = extra
