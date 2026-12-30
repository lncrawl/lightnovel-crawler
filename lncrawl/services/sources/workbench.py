"""What the source editor uses to write, check and repair a definition.

The tools are the interpreter's own. It reads bases from the published copies only, so everything
here hands it a document that is merged already, with the bases of this server.

A tool answers with what went wrong rather than raising it: the site at the other end fails in
every way there is, and that is what somebody opened the editor to find out.
"""

from __future__ import annotations

from collections import OrderedDict
import logging
from threading import Lock
from typing import Any

from scraper import extract_base
import yaml

from ...context import ctx
from ...exceptions import ServerErrors
from ...server.models import (
    PageDigest,
    PageMatch,
    PageMatches,
    SourceTrial,
    TrialFinding,
)
from .bases import base_file, open_repository, open_with_base, refuse_early, spec_root
from .local import spec_file
from .spec_tier import is_spec

logger = logging.getLogger(__name__)

__all__ = ["describe_page", "merged_text", "select_on_page", "try_search", "try_source"]

#: Pages kept so that trying one selector after another does not ask the site each time.
MAX_PAGES = 8

#: Matches of a selector to show, and how much of each.
MAX_MATCHES = 10
MAX_TEXT = 200


# ------------------------------------------------------------------ #
# A page
# ------------------------------------------------------------------ #

#: (address, rendered) -> (final address, markup)
_pages: OrderedDict[tuple[str, bool], tuple[str, str]] = OrderedDict()
_pages_lock = Lock()


def _read_page(url: str, render: bool, *, again: bool) -> Any:
    """The page at *url* as the interpreter would read it. Asks the site when *again* is true."""
    from sourcelib.core.document import Document  # type: ignore[import-not-found]
    from sourcelib.net.scraper import ScraperFetcher  # type: ignore[import-not-found]

    key = (url, render)
    with _pages_lock:
        kept = None if again else _pages.get(key)
    if kept is None:
        fetcher = ScraperFetcher(session=ctx.scraper.open(extract_base(url)))
        page = fetcher.render(url) if render else fetcher.fetch("GET", url)
        kept = page.url, page.text
        with _pages_lock:
            _pages[key] = kept
            _pages.move_to_end(key)
            while len(_pages) > MAX_PAGES:
                _pages.popitem(last=False)
    return Document.from_html(kept[1], url=kept[0])


def _reason(error: Exception, url: str) -> str:
    from sourcelib.net.scraper import describe_failure  # type: ignore[import-not-found]

    return "; ".join(describe_failure(error, url))


def describe_page(url: str, render: bool = False) -> PageDigest:
    """What the page at *url* offers a definition: what repeats, and what carries the data."""
    from sourcelib.tools.explain import explain  # type: ignore[import-not-found]

    try:
        digest = explain(_read_page(url, render, again=True))
    except Exception as e:
        logger.info(f"Could not describe {url}: {e!r}")
        return PageDigest(url=url, error=_reason(e, url))
    return PageDigest.model_validate(digest.to_dict())


def select_on_page(url: str, selector: str, attr: str = "", render: bool = False) -> PageMatches:
    """What *selector* finds on the page at *url*: the text of each match, or its *attr*."""
    try:
        document = _read_page(url, render, again=False)
    except Exception as e:
        return PageMatches(error=_reason(e, url))
    try:
        found = document.node.select(selector)
    except Exception as e:
        # The first line says it. The rest draws where in the selector it is.
        return PageMatches(error=str(e).strip().split("\n")[0])

    matches = []
    for node in found[:MAX_MATCHES]:
        value = node.get(attr) if attr else node.get_text(" ")
        if isinstance(value, list):
            value = " ".join(value)
        text = " ".join(str(value or "").split())
        matches.append(PageMatch(tag=node.name, text=text[:MAX_TEXT]))
    return PageMatches(total=len(found), matches=matches)


# ------------------------------------------------------------------ #
# A definition
# ------------------------------------------------------------------ #


class _Plain(yaml.SafeDumper):
    """Writes a value out each time. Merging leaves one object in several places."""

    def ignore_aliases(self, data: Any) -> bool:
        return True


def _write(document: dict[str, Any]) -> str:
    return yaml.dump(document, Dumper=_Plain, sort_keys=False, allow_unicode=True, width=100)


def _refuse(content: str) -> None:
    early = refuse_early(content)
    if early:
        raise ServerErrors.invalid_input.with_extra(early[0].describe())


def merged_text(content: str, *, domain: str = "", base: str = "") -> str:
    """The document with everything it gets from the bases it extends."""
    _refuse(content)
    root = spec_root()
    file = base_file(base) if base else spec_file(domain)
    try:
        return _write(open_repository(root, {file: content}).raw(root / file, content))
    except Exception as e:
        raise ServerErrors.invalid_input.with_extra(e) from e


class _Subject:
    """The definition a trial runs, which for a base is that of a site extending it."""

    def __init__(self, content: str, domain: str, base: str, url: str) -> None:
        self.root = spec_root()
        self.trial = SourceTrial()
        if base:
            try:
                self.repository, self.path = open_with_base(base, url, content)
            except RuntimeError as e:
                self.trial.error = str(e)
                return
            text = None
        else:
            if not is_spec(content):
                raise ServerErrors.invalid_input.with_extra("Only a definition can be tried")
            self.repository = open_repository(self.root)
            self.path = self.root / spec_file(domain)
            text = content
            for problem in self.repository.problems(self.path, content):
                self.trial.findings.append(
                    TrialFinding(
                        field=problem.field, ok=False, detail=problem.message, line=problem.line
                    )
                )
            if self.trial.findings:
                self.trial.error = "The definition has mistakes, so it was not run"
                return
        self.spec = self.repository.read(self.path, text)
        self.text = _write(self.repository.raw(self.path, text))

    @property
    def ready(self) -> bool:
        return not self.trial.error

    def fetcher(self) -> Any:
        from sourcelib.net.scraper import ScraperFetcher  # type: ignore[import-not-found]

        return ScraperFetcher(
            session=ctx.scraper.open(
                extract_base(str(self.spec.base_url)),
                rate_limit=float(self.spec.rate_limit or 0.0),
            )
        )


def _report(trial: Any, content: str) -> SourceTrial:
    from sourcelib.spec.lines import line_map, locate  # type: ignore[import-not-found]

    # Its own lines are those of the merged text, which nobody is looking at.
    lines = line_map(content)
    result = SourceTrial.model_validate(trial.to_dict())
    for finding in result.findings:
        finding.line = locate(lines, finding.field)
    return result


def try_source(
    content: str,
    url: str,
    *,
    domain: str = "",
    base: str = "",
    sample: int = 3,
    toc_pages: int | None = None,
) -> SourceTrial:
    """Read the novel at *url* with a definition, and say what each of its fields found."""
    from sourcelib.tools.trial import run_trial  # type: ignore[import-not-found]

    subject = _Subject(content, domain, base, url)
    if not subject.ready:
        return subject.trial
    trial = run_trial(
        subject.path,
        url,
        subject.fetcher(),
        root=subject.root,
        sample=sample,
        toc_pages=toc_pages,
        text=subject.text,
    )
    return _report(trial, content)


def try_search(
    content: str, query: str, *, domain: str = "", base: str = "", url: str = ""
) -> SourceTrial:
    """Search the site for *query*. For a base, *url* is a novel of the site to ask."""
    from sourcelib.tools.trial import run_search_trial  # type: ignore[import-not-found]

    subject = _Subject(content, domain, base, url)
    if not subject.ready:
        return subject.trial
    if subject.spec.search is None:
        return SourceTrial(query=query, error="The definition does not say how to search")
    trial = run_search_trial(
        subject.path, query, subject.fetcher(), root=subject.root, text=subject.text
    )
    return _report(trial, content)
