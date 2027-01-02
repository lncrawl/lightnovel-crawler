from typing import Any

from ...context import ctx
from ...dao import (
    Chapter,
    Job,
    JobType,
    LanguageCode,
    OutputFormat,
    User,
    Volume,
)
from ...exceptions import ServerErrors
from ...utils.url_tools import is_public
from .insert import JobInserter


class JobCreator(JobInserter):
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
        if volume is not None:
            self._add_volume(data, novel_id, volume)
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
        volumes: list[int] | None = None,
        **data: Any,
    ) -> Job:
        """Make a book of the novel, of its *volume*, or of each of its *volumes*."""
        data.update(formats=list(formats), language=language, volume=volume)
        if volumes:
            data["volume_serials"] = volumes
        self._add_novel(data, novel_id)
        only = volumes[0] if volumes and len(volumes) == 1 else volume
        if only is not None:
            self._add_volume(data, novel_id, only)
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
