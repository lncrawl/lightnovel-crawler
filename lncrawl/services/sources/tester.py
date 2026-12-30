from collections.abc import Callable
import hashlib
import json
import types
from typing import Any

from scraper import extract_base, extract_host
import yaml

from lncrawl.context import ctx
from lncrawl.core import Chapter, Crawler, Novel, PageSoup
from lncrawl.services.sources.bases import crawler_with_base
from lncrawl.services.sources.helper import extract_crawlers
from lncrawl.services.sources.spec_tier import is_spec, parse_spec
from lncrawl.utils.log_sink import LogSink


def parse_content(host: str, content: str) -> type[Crawler]:
    if is_spec(content):
        return parse_spec(ctx.config.crawler.spec_sources, host, content)
    mod_name = hashlib.md5(content.encode()).hexdigest()
    module = types.ModuleType(mod_name)
    module.__file__ = f"{mod_name}_test.py"
    exec(compile(content, module.__file__, "exec"), module.__dict__)
    for constructor in extract_crawlers(module):
        for url in constructor.base_url:
            if extract_host(host) == extract_host(url):
                return constructor
    raise RuntimeError(f"No crawler found for {host}")


def run_crawler_test(
    url: str,
    content: str,
    emit: Callable[[str], Any],
    base: str | None = None,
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
        meta("extras", str(novel.get_extras()))
        meta("volumes", f"{len(novel.volumes)}")
        meta("chapters", f"{len(novel.chapters)}")

        section("Novel Data")
        # Through JSON, because YAML refuses the text of a tag, which is a kind of `str`
        data = json.loads(json.dumps(novel.to_dict()))
        emit(yaml.safe_dump(data, indent=4, sort_keys=False, allow_unicode=True))
        divider()

    def show_chapter(chapter: Chapter):
        meta("title", repr(chapter.title))
        meta("volume", repr(chapter.volume))
        meta("images", repr(chapter.images))
        meta("extras", str(chapter.get_extras()))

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
        constructor = parse_content(origin, content)
    show_crawler_cls(constructor)

    # Pipe the crawler's internal log sink to our stdout emitter. A definition has no module of
    # its own to log from, so it has none.
    crawler_log_sink = getattr(constructor, "__logs__", None)
    if isinstance(crawler_log_sink, LogSink):
        crawler_log_sink.attach(emit)

    step("Initializing crawler")
    crawler = constructor(
        origin=origin,
        scraper=ctx.scraper.open(
            origin,
            rate_limit=constructor.request_rate_limit,
        ),
    )
    crawler.initialize()
    meta("origin", origin)

    step("Reading novel info")
    novel = Novel(url=url)
    meta("url", url)
    crawler.read_novel(novel)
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
