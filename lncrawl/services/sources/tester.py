from collections.abc import Callable
from dataclasses import asdict
import json
from threading import Event
from typing import Any

from scraper import PageSoup, extract_base
from sourcelib.models import Chapter, Novel
import yaml

from lncrawl.context import ctx
from lncrawl.services.crawling.crawler import Crawler
from lncrawl.services.sources.bases import crawler_with_base
from lncrawl.services.sources.spec_tier import parse_spec


def _without_empty(value: Any) -> Any:
    if isinstance(value, dict):
        value = {k: _without_empty(v) for k, v in value.items()}
        return {k: v for k, v in value.items() if v not in (None, "", [], {})}
    if isinstance(value, list):
        return [_without_empty(v) for v in value]
    return value


def run_crawler_test(
    url: str,
    content: str,
    emit: Callable[[str], Any],
    base: str | None = None,
    signal: Event | None = None,
) -> None:
    """Read the novel at *url* with *content*, which is a source, or the base called *base*."""
    _W = 50

    def step(msg: str) -> None:
        emit(f"\n>>> {msg}")

    def meta(key: str, value: str) -> None:
        emit(f"    {key}: {value}")

    def section(title: str) -> None:
        prefix = f"─── {title} "
        suffix = "─" * max(1, _W - len(prefix))
        emit("\n" + prefix + suffix)

    def divider():
        emit("─" * _W)

    def show_novel(novel: Novel):
        meta("title", novel.title)
        meta("cover", novel.cover_url)
        meta("author", novel.author)
        meta("language", novel.language or "")
        meta("manga", str(novel.is_manga))
        meta("MTL", str(novel.is_mtl))
        meta("tags", ", ".join(novel.tags))
        meta("status", novel.status or "")
        meta("alternative titles", ", ".join(novel.alt_titles))
        meta("translators", ", ".join(novel.translators))
        meta("volumes", f"{len(novel.volumes)}")
        meta("chapters", f"{len(novel.chapters)}")

        section("Novel Data")
        # Through JSON, because YAML refuses the text of a tag, which is a kind of `str`
        data = json.loads(json.dumps(_without_empty(asdict(novel)), default=str))
        emit(yaml.safe_dump(data, indent=4, sort_keys=False, allow_unicode=True))
        divider()

    def show_chapter(chapter: Chapter):
        meta("title", repr(chapter.title))
        meta("volume", repr(chapter.volume))
        meta("images", repr(chapter.images))
        meta("extras", str(chapter.extras))

        section(f"Chapter {chapter.id}")
        emit(PageSoup.create(chapter.body).find("body").prettify(True))
        emit("─" * 50)

    def show_crawler_cls(crawler_cls: type[Crawler]):
        meta("class", repr(crawler_cls))
        meta("supported urls", ", ".join(crawler_cls.base_url))
        meta("login", str(crawler_cls.can_login))
        meta("search", str(crawler_cls.can_search))
        meta("language", str(crawler_cls.language))
        meta("has_mtl", str(crawler_cls.has_mtl))
        meta("has_manga", str(crawler_cls.has_manga))

    step("Parsing content")
    origin = extract_base(url)
    if base:
        constructor = crawler_with_base(base, url, content)
    else:
        constructor = parse_spec(ctx.config.crawler.spec_sources, origin, content)
    show_crawler_cls(constructor)

    step("Initializing crawler")
    crawler = constructor(
        ctx.scraper.open(
            origin,
            rate_limit=constructor.request_rate_limit,
            signal=signal,
        )
    )
    crawler.novel_url = url
    meta("origin", origin)

    step("Reading novel info")
    meta("url", url)
    novel = crawler.read_novel(url)
    crawler.format_novel(novel)
    show_novel(novel)

    chapters: list[Chapter] = []
    if novel.chapters:
        chapters.append(novel.chapters[0])
    if len(novel.chapters) > 1:
        chapters.append(novel.chapters[-1])

    for chapter in chapters:
        step(f"Downloading chapter {chapter.id}")
        meta("url", chapter.url)
        crawler.download_chapter(chapter)
        crawler.format_chapter(chapter)
        show_chapter(chapter)
