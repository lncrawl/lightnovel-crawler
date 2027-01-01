from contextlib import contextmanager
from difflib import SequenceMatcher
import gc
import logging
from pathlib import Path
from threading import Event

from pydantic import HttpUrl
from scraper import extract_host
from sourcelib.models import Chapter as CrawlerChapter, SearchResult
import sqlmodel as sq

from ...context import ctx
from ...dao import Chapter, ChapterImage, Novel
from ...enums import LanguageCode
from ...exceptions import LNException, OutdatedChapter, ServerError, ServerErrors
from ..content.chapters import EMPTY_ATTEMPTS_KEY
from .crawler import Crawler
from .tiers import is_current, is_stale, stamp

logger = logging.getLogger(__name__)

# How often a chapter that came back empty is fetched again before it is left alone
MAX_EMPTY_ATTEMPTS = 3

# Seconds a site gets to answer a search of many. The default of `lncrawl search` too.
PROBE_TIMEOUT = 30.0


def _normalize_language(lang: str | None) -> str | None:
    """A known base language code or None. Source-derived values include
    'multi' and regional variants (zh-cn) that must not reach the CHAR(2)
    Novel.language column."""
    if not lang:
        return None
    base = lang.strip().lower().split("-")[0]
    try:
        return LanguageCode(base).value
    except ValueError:
        return None


def _as_crawler_chapter(chapter: Chapter) -> CrawlerChapter:
    """What a crawler is given to download *chapter*, with all that its list said of it."""
    try:
        url = HttpUrl(chapter.url)
    except Exception as e:
        raise ServerErrors.invalid_url from e
    if not url.host:
        raise ServerErrors.invalid_url

    return CrawlerChapter(
        id=chapter.serial,
        url=str(url),
        title=chapter.title,
        extras=dict(chapter.extra),
    )


def _origin_of(crawler: Crawler) -> str:
    """What reads a site, for a log line: the file of its definition, if it has one."""
    file = getattr(crawler, "__file__", "")
    return Path(file).name if file else "a guess"


class CrawlerService:
    def __init__(self) -> None:
        pass

    @contextmanager
    def prepare_crawler(
        self,
        user_id: str,
        url: str,
        signal: Event | None = None,
        custom_crawler: Crawler | None = None,
        probe: bool = False,
    ):
        crawler = custom_crawler
        if crawler is None:
            crawler = ctx.sources.init_crawler(
                url,
                timeout=PROBE_TIMEOUT if probe else None,
                probe=probe,
                signal=signal,
                user_id=user_id,
            )

        crawler.novel_url = url
        prev_signal = crawler.scraper.signal
        if signal:
            crawler.scraper.signal = signal

        try:
            # login
            can_login = getattr(crawler, "can_login", False)
            logged_in = getattr(crawler, "__logged_in__", False)
            if can_login and not logged_in:
                # The user's own login, never another's: it can spend what the account holds.
                login = ctx.site_logins.in_use(user_id, url)
                if login:
                    crawler.login(login.username, login.password)
                    setattr(crawler, "__logged_in__", True)

            yield crawler

        finally:
            crawler.scraper.signal = prev_signal
            if custom_crawler is None:
                crawler.close()
                del crawler
            gc.collect()

    def fetch_novel(
        self,
        user_id: str,
        url: str | HttpUrl,
        signal: Event | None = None,
        custom: Crawler | None = None,
    ) -> Novel:
        # validate url
        if isinstance(url, str):
            url = HttpUrl(url)
        if not url.host:
            raise ServerErrors.invalid_url.with_extra(url)
        novel_url = str(url)

        with self.prepare_crawler(user_id, novel_url, signal, custom) as crawler:
            logger.debug(f"Using {_origin_of(crawler)} to crawl {novel_url}")

            # fetch novel metadata
            model = crawler.read_novel(novel_url)
            if not model.title:
                raise ServerErrors.no_novel_title
            crawler.format_novel(model)

            # get or create novel object
            novel = ctx.novels.find_by_url(novel_url)
            if novel and not model.chapters and ctx.chapters.list_ids(novel.id, limit=1):
                # Before anything is saved, or the chapters it has would be left without volumes.
                raise ServerErrors.no_chapters
            if not novel:
                with ctx.db.session() as sess:
                    novel = Novel(
                        url=novel_url,
                        title=model.title,
                        cover_url=model.cover_url,
                        domain=extract_host(novel_url),
                    )
                    sess.add(novel)
                    sess.commit()

            # update novel info, keeping what is known where the source has nothing to say
            novel.title = model.title
            novel.authors = model.author or novel.authors
            novel.cover_url = model.cover_url or novel.cover_url
            novel.domain = extract_host(novel_url)
            novel.manga = model.is_manga or crawler.has_manga
            novel.mtl = model.is_mtl or crawler.has_mtl
            novel.synopsis = model.synopsis or novel.synopsis
            novel.tags = model.tags or novel.tags
            novel.volume_count = len(model.volumes)
            novel.chapter_count = len(model.chapters)

            # detect novel language
            sample = f"{model.title}\n{model.synopsis or ''}".strip()
            language = ctx.translator.detect_language(sample)
            if not language:
                language = model.language or crawler.language
            novel.language = _normalize_language(language)

            # update novel extra
            extra = {
                **novel.extra,
                **model.extras,
                # Also when empty, so that a refresh clears what is gone.
                "status": model.status,
                "alt_titles": model.alt_titles,
                "translators": model.translators,
            }
            novel.extra = stamp(extra, crawler.version, crawler.tier)

            # save updates
            with ctx.db.session() as sess:
                sess.merge(novel)
                sess.commit()

            # keep the recommendation title index in sync
            ctx.recommendations.index_add(novel.id, novel.title)

            # add or update tags (vocabulary + normalized associations)
            ctx.tags.set_novel_tags(novel.id, novel.tags)

            # add or update volumes
            ctx.volumes.sync(novel.id, model.volumes, model.chapters)

            # add or update chapters
            total = ctx.chapters.sync(novel.id, model.chapters)
            if total != novel.chapter_count:
                novel.chapter_count = total
                with ctx.db.session() as sess:
                    sess.merge(novel)
                    sess.commit()

            # download cover
            crawler.download_cover(
                novel.cover_url or "",
                ctx.files.resolve(novel.cover_file),
            )

            # update output path time (prevents cleaner to delete it)
            ctx.files.utime(f"novels/{novel.id}")

        logger.debug(
            f"Fetched novel: {novel.title} - {novel.chapter_count} chapters | {novel.volume_count} volumes | {novel.url}"
        )
        return novel

    def fetch_chapter(
        self,
        user_id: str,
        chapter_id: str,
        signal: Event | None = None,
        custom: Crawler | None = None,
        refresh: bool = False,
    ) -> Chapter:
        chapter = ctx.chapters.get(chapter_id)
        novel = ctx.novels.get(chapter.novel_id)
        model = _as_crawler_chapter(chapter)

        with self.prepare_crawler(user_id, novel.url, signal, custom) as crawler:
            # check if download is necessary. Staleness needs positive evidence: the same
            # tier, both versions known, and different. A host that moved tiers, or content
            # stamped before this existed, is left alone rather than re-downloaded.
            if (
                not refresh
                and chapter.is_available
                and not is_stale(chapter.extra, crawler.version, crawler.tier)
            ):
                logger.debug(f"Skipped: {novel.title}] - Chapter {chapter.serial}")
                return chapter

            # get chapter content
            try:
                crawler.download_chapter(model)
            except OutdatedChapter:
                # A second time it is the reason: the site does not list the chapter any more.
                chapter = self._list_again(user_id, chapter, crawler, signal)
                model = _as_crawler_chapter(chapter)
                crawler.download_chapter(model)
            crawler.format_chapter(model, chapter.id)

            # The text is stored under the number of the chapter, which a refresh of the novel may
            # have changed since, and must not change until all of this is saved.
            with ctx.chapters.holding(chapter.novel_id):
                chapter = ctx.chapters.get(chapter_id)

                body = model.body or ""
                if not model.success or not body:
                    return self._chapter_came_back_empty(chapter, novel, crawler)

                # save chapter content
                body, images = ctx.images.keep_ids(chapter, body, model.images)
                ctx.files.save_text(chapter.content_file, body)

                # detect language from chapter (strong signal)
                language = ctx.translator.detect_language(body)
                language = _normalize_language(language)
                if language and novel.language != language:
                    # Only this column, as the novel may have been refreshed since it was loaded
                    with ctx.db.session() as sess:
                        sess.exec(
                            sq.update(Novel)
                            .where(sq.col(Novel.id) == novel.id)
                            .values(language=language)
                        )
                        sess.commit()

                # save chapter images
                ctx.images.sync(chapter, images)

                # set extras
                extra = {**chapter.extra, **model.extras}
                chapter.extra = stamp(extra, crawler.version, crawler.tier)

                # update title and status
                chapter.is_done = True
                chapter.title = model.title

                # update db
                with ctx.db.session() as sess:
                    sess.merge(chapter)
                    sess.commit()

            logger.debug(f"Downloaded chapter: {novel.title}] - Chapter {chapter.serial}")
            return chapter

    def _list_again(
        self,
        user_id: str,
        chapter: Chapter,
        crawler: Crawler,
        signal: Event | None,
    ) -> Chapter:
        """Read the chapter list of the novel again, and return what it has for *chapter*.

        For a chapter that another crawler listed, where this one fetches a chapter by something
        that only its own list gives. Nothing reads the list on the way to a chapter otherwise.
        """
        # One at a time, as the chapters of a novel tend to fail together.
        with ctx.chapters.holding(chapter.novel_id):
            novel = ctx.novels.get(chapter.novel_id)
            # Once for a novel. After that the list is this crawler's, and reading it for every
            # chapter that the site has dropped would ask for it hundreds of times.
            if not is_current(novel.extra, crawler.version, crawler.tier):
                logger.info(f"Reading the chapter list again, made by another crawler: {novel.url}")
                self.fetch_novel(user_id, novel.url, signal, crawler)
        try:
            return ctx.chapters.get(chapter.id)
        except ServerError as e:
            raise LNException(
                "This chapter could not be read: the site does not list it any more"
            ) from e

    def _chapter_came_back_empty(
        self,
        chapter: Chapter,
        novel: Novel,
        crawler: Crawler,
    ) -> Chapter:
        attempts = int(chapter.extra.get(EMPTY_ATTEMPTS_KEY) or 0) + 1
        ctx.health.record(
            extract_host(novel.url),
            "empty_body",
            f"chapter {chapter.serial} ({chapter.url})",
        )

        extra = dict(**chapter.extra)
        extra[EMPTY_ATTEMPTS_KEY] = attempts
        chapter.extra = stamp(extra, crawler.version, crawler.tier)
        chapter.is_done = attempts >= MAX_EMPTY_ATTEMPTS

        with ctx.db.session() as sess:
            sess.merge(chapter)
            sess.commit()

        logger.warning(
            "Empty chapter body: %s - Chapter %s (attempt %d of %d)",
            novel.title,
            chapter.serial,
            attempts,
            MAX_EMPTY_ATTEMPTS,
        )
        return chapter

    def fetch_image(
        self,
        user_id: str,
        image_id: str,
        signal: Event | None = None,
        custom: Crawler | None = None,
        refresh: bool = False,
    ) -> ChapterImage:
        image = ctx.images.get(image_id)
        novel = ctx.novels.get(image.novel_id)
        try:
            url = HttpUrl(image.url)
        except Exception as e:
            raise ServerErrors.invalid_url from e
        if not url.host:
            raise ServerErrors.invalid_url

        with self.prepare_crawler(user_id, novel.url, signal, custom) as crawler:
            # check if download is necessary
            if (
                not refresh
                and image.is_available
                and not is_stale(image.extra, crawler.version, crawler.tier)
            ):
                logger.debug(f"Skipped: {novel.title}] - Image {image.id}")
                return image

            # download image, unless another chapter has the same one
            ctx.images.reuse(image)
            file = ctx.files.resolve(image.image_file)
            crawler.download_image(str(url), file)

            image.is_done = file.is_file()
            image.extra = stamp(dict(**image.extra), crawler.version, crawler.tier)

            # update db
            with ctx.db.session() as sess:
                sess.merge(image)
                sess.commit()

            logger.debug(f"Downloaded image: {novel.title}] - Image {image.id}")
            return image

    def search_novel(
        self,
        user_id: str,
        query: str,
        domain: str,
        signal: Event | None = None,
        custom: Crawler | None = None,
        probe: bool = False,
    ) -> list[SearchResult]:
        """Search *domain* for *query*, best match first.

        *probe* is for one source of many: see `ScraperService.probe`.
        """
        # get crawler
        source = ctx.sources.get_source(domain)
        with self.prepare_crawler(user_id, source.url, signal, custom, probe) as crawler:
            logger.debug(f"Using {_origin_of(crawler)} to search {domain}")
            results = crawler.search(query)
            results.sort(key=lambda x: -SequenceMatcher(a=x.title, b=query).ratio())
            return results
