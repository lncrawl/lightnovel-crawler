from typing import Any

import sqlmodel as sq
from sqlmodel import Session

from ...context import ctx
from ...dao import (
    ActivityType,
    Job,
    JobPriority,
    JobType,
    LanguageCode,
    OutputFormat,
    User,
)
from ...exceptions import AbortedException, ServerErrors
from ...utils.url_tools import is_public
from .progress import JobProgress
from .queries import matching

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

_SEARCH_JOB_TYPES = frozenset({JobType.SEARCH_SOURCE, JobType.SEARCH_ALL_SOURCES})


class JobCreator(JobProgress):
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
        data.update(volume_id=volume_id, volume_serial=volume.serial)
        self._add_novel(data, volume.novel_id)
        return self._create(user, JobType.VOLUME, data, parent_id, depends_on)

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
        data.update(chapter_id=chapter_id, chapter_serial=chapter.serial)
        self._add_novel(data, chapter.novel_id)
        return self._create(user, JobType.CHAPTER, data, parent_id, depends_on)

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
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        chapter = ctx.chapters.get(chapter_id)
        data.update(chapter_id=chapter_id, chapter_serial=chapter.serial, language=language)
        self._add_novel(data, chapter.novel_id)
        return self._create(user, JobType.CHAPTER_TRANSLATION, data, parent_id, depends_on)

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
        data.update(volume_id=volume_id, volume_serial=volume.serial, language=language)
        self._add_novel(data, volume.novel_id)
        return self._create(user, JobType.VOLUME_TRANSLATION, data, parent_id, depends_on)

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

    def fetch_image(
        self,
        user: User,
        image_id: str,
        *,
        parent_id: str | None = None,
        depends_on: str | None = None,
        **data: Any,
    ) -> Job:
        data.update(image_id=image_id, url=ctx.images.get(image_id).url)
        return self._create(user, JobType.IMAGE, data, parent_id, depends_on)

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
        source = ctx.sources.get_source(domain)
        if not source.can_search:
            raise ServerErrors.search_not_supported.with_extra(domain)
        data.update(
            query=query.strip().casefold(),
            search_results=[],
            domain=domain,
            url=source.url,
        )
        return self._create(user, JobType.SEARCH_SOURCE, data, parent_id, depends_on)

    # -------------------------------------------------------------------------
    #                            Internal Methods
    # -------------------------------------------------------------------------
    def _ensure_user_access_limit(self, sess: Session, user: User) -> None:
        limit = ctx.tier.max_active_jobs(user)
        search_limit = ctx.tier.max_active_search_jobs(user)
        if limit is None and search_limit is None:
            return
        is_search = sq.col(Job.type).in_(_SEARCH_JOB_TYPES)
        active, searches = sess.exec(
            sq.select(sq.func.count(), sq.func.count(sq.case((is_search, 1)))).where(
                *matching(user_id=user.id, is_done=False)
            )
        ).one()
        if limit is not None and active >= limit:
            raise ctx.tier.job_limit_reached(user, active)
        if search_limit is not None and searches >= search_limit:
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
        domain = self._resolve_domain(type, data)
        with ctx.db.session() as sess:
            if parent_id is None:
                if not unlimited:
                    self._ensure_user_access_limit(sess, user)
                priority = ctx.tier.job_priority(user)
            else:
                self._lock_parents(sess, parent_id)
                # Not the one of the tier: an administrator may have given the request another
                priority = sess.exec(
                    sq.select(Job.priority).where(
                        Job.id == parent_id,
                        sq.col(Job.is_done).is_(False),
                    )
                ).first()
                if priority is None:
                    raise AbortedException()  # canceled or deleted while its worker adds jobs to it
                self._update_up(sess, parent_id, total=1, inclusive=True)

            job = Job(
                type=type,
                extra=data,
                user_id=user.id,
                depends_on=depends_on,
                parent_job_id=parent_id,
                priority=JobPriority(priority),
                domain=domain,
            )
            sess.add(job)
            if error is not None:
                # In the same commit, or a worker could run what was just refused.
                self._fail(sess, job.id, error)
            sess.commit()
            sess.refresh(job)

        if parent_id is None:
            ctx.activity.record(user.id, ActivityType.REQUEST, job.id)
        return job
