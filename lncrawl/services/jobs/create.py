from typing import Any

import sqlmodel as sq
from sqlmodel import Session

from ...context import ctx
from ...dao import (
    ActivityType,
    Chapter,
    Job,
    JobType,
    LanguageCode,
    Novel,
    OutputFormat,
    User,
    Volume,
)
from ...exceptions import AbortedException, ServerErrors
from ...utils.time_utils import current_timestamp
from ...utils.url_tools import is_public
from .queries import matching
from .queue import READING_JOB_TYPES, JobQueue

# Job types that make HTTP requests to a single source domain in their own run().
# Only these count for the jobs that a source takes at once.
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

_SEARCH_JOB_TYPES = frozenset(
    {
        JobType.SEARCH_SOURCE,
        JobType.SEARCH_ALL_SOURCES,
    }
)

# Chapters that a user of any tier can have open to read. Nobody who reads gets there, but a script
# could ask for a whole novel this way.
_MAX_OPEN_CHAPTERS = 10


class JobCreator(JobQueue):
    """Makes the jobs of every type."""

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
        source = ctx.sources.find_source(domain)
        if not source and not ctx.config.crawler.allow_private_addresses and not is_public(url):
            raise ServerErrors.invalid_url.with_extra(f"{domain} is not a public address")
        data["url"] = url
        novel = ctx.novels.find_by_url(url)
        if novel:
            data["novel_id"] = novel.id
        type = JobType.FULL_NOVEL if full else JobType.NOVEL
        return self._create(user, type, data, parent_id, depends_on)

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
        type = JobType.FULL_NOVEL if full else JobType.NOVEL
        return self._create(user, type, {"url": url}, parent_id, error=error)

    def fetch_many_novels(
        self,
        user: User,
        *urls: str,
        full: bool = False,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data["urls"] = list(dict.fromkeys(urls))
        type = JobType.FULL_NOVEL_BATCH if full else JobType.NOVEL_BATCH
        return self._create(user, type, data, parent_id, depends_on)

    def fetch_volume(self, user: User, volume_id: str) -> Job:
        found = self._describe(Volume, [volume_id])
        if not found:
            raise ServerErrors.no_such_volume
        return self._create(user, JobType.VOLUME, found[0])

    def fetch_many_volumes(
        self,
        user: User,
        *volume_ids: str,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data["volume_ids"] = list(volume_ids)
        return self._create(user, JobType.VOLUME_BATCH, data, parent_id, depends_on)

    def fetch_chapter(self, user: User, chapter_id: str) -> Job:
        found = self._describe(Chapter, [chapter_id])
        if not found:
            raise ServerErrors.no_such_chapter
        return self._create(user, JobType.CHAPTER, found[0])

    def fetch_many_chapters(
        self,
        user: User,
        *chapter_ids: str,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data["chapter_ids"] = list(chapter_ids)
        return self._create(user, JobType.CHAPTER_BATCH, data, parent_id, depends_on)

    def translate_chapter(
        self,
        user: User,
        chapter_id: str,
        language: LanguageCode,
        depends_on: str | None = None,
    ) -> Job:
        found = self._describe(Chapter, [chapter_id], language)
        if not found:
            raise ServerErrors.no_such_chapter
        return self._create(user, JobType.CHAPTER_TRANSLATION, found[0], depends_on=depends_on)

    def translate_many_chapters(
        self,
        user: User,
        *chapter_ids: str,
        language: LanguageCode,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data.update(chapter_ids=list(chapter_ids), language=language)
        return self._create(user, JobType.CHAPTER_TRANSLATION_BATCH, data, parent_id, depends_on)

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
        data["language"] = language
        self._add_novel(data, novel_id)
        type = JobType.FULL_NOVEL_TRANSLATION if full else JobType.NOVEL_TRANSLATION
        return self._create(user, type, data, parent_id, depends_on)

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
        data.update(novel_ids=list(novel_ids), language=language)
        type = JobType.FULL_NOVEL_TRANSLATION_BATCH if full else JobType.NOVEL_TRANSLATION_BATCH
        return self._create(user, type, data, parent_id, depends_on)

    def translate_volume(self, user: User, volume_id: str, language: LanguageCode) -> Job:
        found = self._describe(Volume, [volume_id], language)
        if not found:
            raise ServerErrors.no_such_volume
        return self._create(user, JobType.VOLUME_TRANSLATION, found[0])

    def translate_many_volumes(
        self,
        user: User,
        *volume_ids: str,
        language: LanguageCode,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data.update(volume_ids=list(volume_ids), language=language)
        return self._create(user, JobType.VOLUME_TRANSLATION_BATCH, data, parent_id, depends_on)

    def fetch_image(self, user: User, image_id: str) -> Job:
        data = {"image_id": image_id, "url": ctx.images.get(image_id).url}
        return self._create(user, JobType.IMAGE, data)

    def fetch_many_images(
        self,
        user: User,
        *image_ids: str,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data["image_ids"] = list(image_ids)
        return self._create(user, JobType.IMAGE_BATCH, data, parent_id, depends_on)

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
        data.update(format=format, language=language, volume=volume)
        self._add_novel(data, novel_id)
        return self._create(user, JobType.ARTIFACT, data, parent_id, depends_on)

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
        data.update(formats=list(formats), language=language, volume=volume)
        self._add_novel(data, novel_id)
        return self._create(user, JobType.ARTIFACT_BATCH, data, parent_id, depends_on)

    def fetch_missing_chapters(
        self,
        user: User,
        novel_id: str,
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        self._add_novel(data, novel_id)
        return self._create(user, JobType.FETCH_MISSING, data, parent_id, depends_on)

    def fetch_latest(
        self,
        user: User,
        novel_id: str,
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        self._add_novel(data, novel_id)
        return self._create(user, JobType.FETCH_LATEST, data, parent_id, depends_on)

    def search_all_sources(
        self,
        user: User,
        query: str,
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data.update(query=query.strip().casefold(), search_results=[])
        return self._create(user, JobType.SEARCH_ALL_SOURCES, data, parent_id, depends_on)

    def search_single_source(self, user: User, query: str, domain: str) -> Job:
        return self._create(user, JobType.SEARCH_SOURCE, self._search_data(query, domain))

    # -------------------------------------------------------------------------
    #                         Many steps of one job
    # -------------------------------------------------------------------------
    def add_chapters(
        self,
        parent: Job,
        chapter_ids: list[str],
        language: LanguageCode | None = None,
    ) -> list[Job]:
        """Fetch chapters as steps of *parent*, or translate them to *language*."""
        type = JobType.CHAPTER_TRANSLATION if language else JobType.CHAPTER
        return self._add_steps(parent, type, self._describe(Chapter, chapter_ids, language))

    def add_volumes(
        self,
        parent: Job,
        volume_ids: list[str],
        language: LanguageCode | None = None,
    ) -> list[Job]:
        """Fetch volumes as steps of *parent*, or translate them to *language*."""
        type = JobType.VOLUME_TRANSLATION if language else JobType.VOLUME
        return self._add_steps(parent, type, self._describe(Volume, volume_ids, language))

    def add_images(self, parent: Job, image_ids: list[str]) -> list[Job]:
        """Download images as steps of *parent*, which knows their novel and chapter."""
        about = {
            key: parent.extra.get(key)
            for key in ("novel_id", "novel_title", "chapter_id", "chapter_title")
        }
        urls = {image.id: image.url for image in ctx.images.get_many(image_ids)}
        items = [{**about, "image_id": id, "url": urls[id]} for id in image_ids if id in urls]
        return self._add_steps(parent, JobType.IMAGE, items)

    def add_searches(self, parent: Job, query: str, domains: list[str]) -> list[Job]:
        """Search sources as steps of *parent*."""
        items = [self._search_data(query, domain) for domain in domains]
        return self._add_steps(parent, JobType.SEARCH_SOURCE, items)

    # -------------------------------------------------------------------------
    #                            Internal Methods
    # -------------------------------------------------------------------------
    @staticmethod
    def _search_data(query: str, domain: str) -> dict[str, Any]:
        source = ctx.sources.get_source(domain)
        if not source.can_search:
            raise ServerErrors.search_not_supported.with_extra(domain)
        return {
            "query": query.strip().casefold(),
            "search_results": [],
            "domain": domain,
            "url": source.url,
        }

    @staticmethod
    def _describe(
        table: type[Chapter] | type[Volume],
        ids: list[str],
        language: LanguageCode | None = None,
    ) -> list[dict[str, Any]]:
        """What a job notes about each chapter or volume, in the order of *ids*.

        One that is gone is left out.
        """
        name = "chapter" if table is Chapter else "volume"
        with ctx.db.session() as sess:
            rows = sess.exec(
                sq.select(table.id, table.serial, table.novel_id, Novel.title)
                .join(Novel, sq.col(Novel.id) == table.novel_id)
                .where(sq.col(table.id).in_(ids))
            ).all()
        found: dict[str, dict[str, Any]] = {}
        for id, serial, novel_id, title in rows:
            found[id] = {
                f"{name}_id": id,
                f"{name}_serial": serial,
                "novel_id": novel_id,
                "novel_title": title,
            }
            if language:
                found[id]["language"] = language
        return [found[id] for id in ids if id in found]

    def _ensure_user_access_limit(self, sess: Session, user: User, type: JobType) -> None:
        """Refuse a request of *type* when the user has too many open.

        A chapter that is opened to read and the other requests do not count for each other.
        """
        limit = ctx.tier.max_active_jobs(user)
        search_limit = ctx.tier.max_active_search_jobs(user)
        if limit is None and search_limit is None:
            return
        is_search = sq.col(Job.type).in_(_SEARCH_JOB_TYPES)
        is_reading = sq.col(Job.type).in_(READING_JOB_TYPES)
        active, searches, reading = sess.exec(
            sq.select(
                sq.func.count(),
                sq.func.count(sq.case((is_search, 1))),
                sq.func.count(sq.case((is_reading, 1))),
            ).where(*matching(user_id=user.id, is_done=False))
        ).one()
        if type in READING_JOB_TYPES:
            active = reading
            limit = limit and max(limit, _MAX_OPEN_CHAPTERS)
        else:
            active -= reading
        if limit is not None and active >= limit:
            raise ctx.tier.job_limit_reached(user, active)
        if type in _SEARCH_JOB_TYPES and search_limit is not None and searches >= search_limit:
            raise ctx.tier.search_job_limit_reached(user, searches)

    @staticmethod
    def _add_novel(data: dict[str, Any], novel_id: str) -> None:
        """Name the novel of a job in its *data*. A parent that knows the title passes it on."""
        data["novel_id"] = novel_id
        if not data.get("novel_title"):
            data["novel_title"] = ctx.novels.get(novel_id).title

    @staticmethod
    def _resolve_domain(type: JobType, data: dict[str, Any]) -> str | None:
        """Resolve the single source domain for throttled crawl jobs (else None)."""
        if type not in _DOMAIN_JOB_TYPES:
            return None
        if data.get("domain"):
            return data["domain"]
        try:
            if data.get("url"):
                return ctx.sources.get_domain(data["url"])
            # Older jobs for a chapter do not name its novel, and one of them can be made again
            novel_id = data.get("novel_id") or ctx.chapters.get(data["chapter_id"]).novel_id
            return ctx.novels.get(novel_id).domain
        except Exception:
            return None

    def _create(
        self,
        user: User,
        type: JobType,
        data: dict[str, Any],
        parent_id: str | None = None,
        depends_on: str | None = None,
        *,
        error: str | None = None,
        unlimited: bool = False,
    ) -> Job:
        job = Job(
            type=type,
            extra=data,
            user_id=user.id,
            depends_on=depends_on,
            parent_job_id=parent_id,
            domain=self._resolve_domain(type, data),
        )
        with ctx.db.session() as sess:
            if parent_id is None:
                if not unlimited:
                    self._ensure_user_access_limit(sess, user, type)
                job.priority = ctx.tier.job_priority(user)
                job.request_id = job.id
            else:
                parent = self._join(sess, parent_id, 1)
                job.priority = parent.priority
                job.request_id = parent.request_id
            self._save(sess, [job], error)

        if parent_id is None:
            ctx.activity.record(user.id, ActivityType.REQUEST, job.id)
            if job.is_done:
                ctx.job_notifier.notify(job.id)
        return job

    def _add_steps(self, parent: Job, type: JobType, items: list[dict[str, Any]]) -> list[Job]:
        """Add a step for each of *items* to a job, all at once."""
        if not items:
            return []
        steps: list[Job] = []
        domains: dict[str, str | None] = {}
        for data in items:
            source = data.get("domain") or data.get("url") or data["novel_id"]
            if source not in domains:
                domains[source] = self._resolve_domain(type, data)
            steps.append(
                Job(
                    type=type,
                    extra=data,
                    user_id=parent.user_id,
                    parent_job_id=parent.id,
                    domain=domains[source],
                )
            )
        with ctx.db.session() as sess:
            before = self._join(sess, parent.id, len(steps))
            # They are listed and run by their times, so each gets its own, after earlier steps
            for time, step in enumerate(steps, current_timestamp() + before.total):
                step.priority = before.priority
                step.request_id = before.request_id
                step.created_at = time
                step.updated_at = time
            self._save(sess, steps)
        return steps

    def _join(self, sess: Session, parent_id: str, total: int) -> Any:
        """Count new steps on a job and those above it. Returns the job as it was before."""
        parent = self._lock_open(sess, parent_id)
        if not parent:
            raise AbortedException()  # canceled or deleted while its worker adds jobs to it
        self._update_up(sess, parent_id, total=total, inclusive=True)
        return parent

    def _save(self, sess: Session, jobs: list[Job], error: str | None = None) -> None:
        """Put new jobs into the queue, or fail those that are refused."""
        sess.add_all(jobs)
        sess.flush()
        for job in jobs:
            reason = error
            if not reason and job.domain and not self.can_wait(job) and ctx.pauses.left(job.domain):
                reason = ctx.pauses.reason(job.domain)
            if reason:
                self._fail(sess, job.id, reason)
                sess.refresh(job)
        sess.commit()
        ctx.scheduler.wake()
