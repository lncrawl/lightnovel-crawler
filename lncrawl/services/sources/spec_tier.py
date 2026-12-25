"""Serving a host from a declarative spec instead of a Python crawler.

The interpreter lives in its own package and knows nothing about this application, so this
module is the whole seam between them: it turns a spec into something `Crawler`-shaped, and it
maps the interpreter's models onto this application's.

The import is lazy and optional on purpose: a missing interpreter means no spec tier, not a
broken application.

The adapter below should stay a copy rather than a translation. If it starts *fixing up* values
instead of moving them, the two sets of models have diverged and replacing this application's
core stops being a deletion.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import hashlib
import logging
from pathlib import Path
import re
from typing import Any

from ...core import Crawler
from ...core.models import Chapter, Novel, SearchResult, Volume
from ...core.tiers import SPEC

logger = logging.getLogger(__name__)

__all__ = ["available", "is_spec", "load_specs", "parse_spec", "to_novel"]


def available() -> bool:
    """Whether the interpreter is installed."""
    try:
        import sourcelib  # type: ignore[import-not-found] # noqa: F401
    except ImportError:
        return False
    return True


def _requirement_hint() -> str:
    return (
        "the spec tier needs lncrawl-sourcelib. Install it with: "
        "pip install 'lncrawl-sourcelib[fetch]'"
    )


def _engine() -> tuple[Any, Any]:
    """The interpreter and its fetcher, imported late so the application starts without them."""
    from sourcelib.engine.interpreter import Interpreter  # type: ignore
    from sourcelib.net.scraper import ScraperFetcher  # type: ignore

    return Interpreter, ScraperFetcher


def to_novel(source: Any, novel: Novel) -> None:
    """Copy an interpreter Novel onto this application's, in place.

    One field genuinely differs: the interpreter carries `authors` as a list, because that is
    what a two-author site has and what `all: true` yields. This application stores one
    comma-joined string, so the join happens here and nowhere else. When the application takes
    the list, this line goes and the adapter is a pure copy.
    """
    novel.title = source.title or novel.title
    novel.cover_url = source.cover_url or ""
    novel.author = ", ".join(a for a in source.authors if a)
    novel.synopsis = source.synopsis or ""
    novel.tags = list(source.tags or [])
    if source.language:
        novel.language = source.language
    # Kept with the novel's extras. Set even when empty, so a refresh clears what is gone.
    novel.status = source.status
    novel.alt_titles = list(source.alt_titles)
    novel.translators = list(source.translators)
    novel.is_manga = source.is_manga
    novel.is_mtl = source.is_mtl

    novel.volumes = [Volume(id=v.id, title=v.title) for v in source.volumes]
    novel.chapters = [
        Chapter(
            id=c.id,
            url=c.url,
            title=c.title,
            volume=c.volume,
            **_other_fields(c.extras),
        )
        for c in source.chapters
    ]


def _other_fields(extras: Mapping[str, Any] | None) -> dict[str, Any]:
    """*extras* without the names passed beside them, which a definition is free to use too."""
    taken = ("id", "url", "title", "volume", "info")
    return {k: v for k, v in (extras or {}).items() if k not in taken}


def _search_results(rows: Iterable[Any]) -> list[SearchResult]:
    return [
        SearchResult(title=r.title, url=r.url, info=r.info, **_other_fields(r.extras)) for r in rows
    ]


def build_crawler(spec: Any, root: Path, host: str, path: Path) -> type[Crawler]:
    """A Crawler subclass that interprets *spec*.

    Every instance builds its own interpreter, because the interpreter holds per-crawl state and
    a crawler class is shared by every crawl of its host.
    """
    from sourcelib.spec.validate import capabilities  # type: ignore[import-not-found]

    Interpreter, ScraperFetcher = _engine()
    can = capabilities(spec, set(spec.hooks) if isinstance(spec.hooks, dict) else set())

    class SpecCrawler(Crawler):
        base_url = [str(spec.base_url)]
        tier = SPEC

        # Never left empty: the index derives a language from the file path when a crawler
        # declares none, which for a spec would yield its filename. Detection at crawl time
        # overrides this anyway (source format section 7.4).
        language = spec.language or "en"
        has_mtl = spec.has_mtl
        has_manga = spec.has_manga
        request_rate_limit = spec.rate_limit
        chapters_per_volume = spec.chapters_per_volume
        is_disabled = bool(spec.disabled)
        disable_reason = spec.disabled or ""

        # Derived rather than declared, so a flag cannot drift from what resolves.
        can_search = can["can_search"]
        can_login = can["can_login"]

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._interpreter: Any | None = None

        @property
        def interpreter(self) -> Any:
            if self._interpreter is None:
                self._interpreter = Interpreter.load(
                    spec, ScraperFetcher(session=self.scraper), root=root
                )
            return self._interpreter

        def search(self, query: str) -> Iterable[SearchResult]:
            return _search_results(self.interpreter.search(query))

        def read_novel(self, novel: Novel) -> None:
            to_novel(self.interpreter.read_novel(str(novel.url)), novel)

        def download_chapter(self, chapter: Chapter) -> None:
            # The interpreter needs the novel only for its address, so a bare stand-in is
            # enough. Reading the novel again here would fetch its page once per chapter.
            source = self.interpreter.download_chapter(
                _as_source_novel(self.novel_url or self.base_url[0]),
                _as_source_chapter(chapter),
            )
            chapter.body = source.body
            chapter.images = dict(source.images or {})

    SpecCrawler.__name__ = f"Spec_{host.replace('.', '_').replace('-', '_')}"
    SpecCrawler.__qualname__ = SpecCrawler.__name__

    # The registry expects what `extract_crawlers` sets on an imported .py crawler. A spec is
    # not imported, so they are set here rather than discovered.
    setattr(SpecCrawler, "__id__", hashlib.md5(f"spec:{host}".encode()).hexdigest())
    setattr(SpecCrawler, "__file__", str(path))
    # An integer, because the index casts it. A content digest arrives with the manifest, and
    # the value stamped on stored content is already normalised to a string in core/tiers.py.
    setattr(SpecCrawler, "version", _mtime(path))
    return SpecCrawler


def is_spec(content: str) -> bool:
    """Whether *content* is a definition rather than a Python crawler."""
    return re.search(r"^spec:\s*\d", content, re.MULTILINE) is not None


def parse_spec(
    root: Path | None, host: str, content: str, file: Path | None = None
) -> type[Crawler]:
    """A Crawler for a definition that is not among the published ones, such as one being edited.

    The bases and hooks it names are still read from *root*. *file* is where the content is kept,
    if it is.
    """
    if root is None:
        raise RuntimeError("The declarative sources have not been downloaded yet")
    if not available():
        raise RuntimeError(_requirement_hint())

    from sourcelib.repository import Repository, normalise_host  # type: ignore

    host = normalise_host(host)
    repository = Repository(root)
    path = repository.spec_path(host)
    problems = repository.problems(path, content)
    if problems:
        raise RuntimeError("\n".join(f"line {p.line}: {p}" if p.line else str(p) for p in problems))
    return build_crawler(repository.read(path, content), root, host, file or path)


def _mtime(path: Path) -> int:
    try:
        return int(path.stat().st_mtime)
    except OSError:  # pragma: no cover - the registry just read this file
        return 0


def _as_source_novel(url: str) -> Any:
    from sourcelib.models import Novel as SourceNovel  # type: ignore[import-not-found]

    return SourceNovel(url=str(url))


def _as_source_chapter(chapter: Chapter) -> Any:
    from sourcelib.models import Chapter as SourceChapter  # type: ignore[import-not-found]

    known = ("id", "url", "title", "volume", "body", "images", "success")
    return SourceChapter(
        id=int(chapter.id),
        url=str(chapter.url or ""),
        title=str(chapter.title or ""),
        volume=chapter.volume,
        extras={k: v for k, v in chapter.items() if k not in known and not k.startswith("__")},
    )


def load_specs(root: Path | None) -> dict[str, type[Crawler]]:
    """Every servable spec under *root*, as host -> Crawler subclass.

    Returns nothing at all when the interpreter is absent or the directory does not exist, so a
    checkout without either behaves exactly as it does today.
    """
    if root is None or not Path(root).is_dir():
        return {}
    if not available():
        logger.info(_requirement_hint())
        return {}

    from sourcelib import Registry  # type: ignore[import-not-found]

    registry = Registry.load(Path(root))
    for path, reason in registry.problems:
        logger.warning(f"\\[{path}] spec could not be read: {reason}")

    built: dict[str, type[Crawler]] = {}
    for entry in registry.served:
        try:
            built[entry.host] = build_crawler(entry.spec, Path(root), entry.host, entry.path)
        except Exception as error:
            logger.warning(f"\\[{entry.path}] spec could not be loaded: {error!r}")
    return built
