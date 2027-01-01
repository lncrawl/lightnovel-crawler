"""Sources an administrator added or edited on this server.

They are kept apart from the synced copies, which the next sync would overwrite, and they serve
their hosts ahead of those: somebody chose them for this server, whatever is published. A copy is
dropped once the same text has been published, so that later fixes arrive again.
"""

from __future__ import annotations

from collections.abc import Generator
import json
import logging
import os
from pathlib import Path
from threading import Event
from typing import Any

from scraper import extract_base, extract_host

from ...context import ctx
from ...exceptions import ServerErrors
from ...server.models import SourceDraft, SourceProblem
from ..crawling.crawler import Crawler
from ..network.diagnosis import explain
from .bases import (
    base_files,
    open_repository,
    read_documents,
    refuse_early,
    spec_root,
)
from .spec_tier import parse_spec

logger = logging.getLogger(__name__)

__all__ = [
    "check_spec",
    "draft_source",
    "load_disabled_here",
    "load_local",
    "remove_local",
    "save_disabled_here",
    "save_local",
    "spec_file",
    "spec_schema",
]


def spec_file(host: str) -> str:
    """Where the definition of *host* lives, relative to any copy of the definitions."""
    from sourcelib.repository import normalise_host

    name = normalise_host(host)
    # It becomes a path on this machine and in a repository.
    if not name or not all(part.replace("-", "").isalnum() for part in name.split(".")):
        raise ServerErrors.invalid_url.with_extra(host)
    return f"specs/{name}.yaml"


# ------------------------------------------------------------------ #
# Editing
# ------------------------------------------------------------------ #


def check_spec(host: str, content: str) -> list[SourceProblem]:
    """Everything wrong with a definition being edited, in the order of its lines."""
    early = refuse_early(content)
    if early:
        return early

    root = spec_root()
    found = open_repository(root).problems(root / spec_file(host), content)
    problems = [SourceProblem(line=p.line, field=p.field, message=p.message) for p in found]
    return sorted(problems, key=lambda p: p.line or 0)


def spec_schema() -> dict[str, Any]:
    """The JSON Schema of a definition, with the bases that can be extended here."""
    from sourcelib.spec.schema import build

    schema = build()
    bases = _bases()
    schema["properties"]["extends"]["examples"] = list(bases)
    # An unknown keyword is ignored by a validator. The editor suggests what a base already has.
    schema["x-bases"] = bases
    return schema


def _bases() -> dict[str, dict[str, list[str]]]:
    """Every base, with the names of the pipes and vars a definition gets by extending it."""
    root = spec_root()
    documents = read_documents(root)
    repository = open_repository(root, published={k: v.text for k, v in documents.items()})
    found: dict[str, dict[str, list[str]]] = {}
    for name in base_files(documents):
        try:
            document = repository.raw(root / name, documents[name].text)
        except Exception as e:
            logger.warning("Failed to read %s: %r", name, e)
            continue
        found[name] = {key: list(document.get(key) or {}) for key in ("pipes", "vars")}
    return found


def draft_source(url: str, again: bool = False, signal: Event | None = None) -> SourceDraft:
    """A definition for the site at *url*, which should be one of its novels.

    Always gives something to start from: when no base reads the site, a blank definition. A site
    that has a source is only tried when *again* is true, such as one that was rebuilt.
    """
    from sourcelib.net.scraper import ScraperFetcher
    from sourcelib.tools.draft import blank, draft

    ctx.sources.ensure_load()
    root = spec_root()
    host = Path(spec_file(extract_host(url))).stem
    if ctx.sources.known_source(host) and not again:
        return SourceDraft(host=host, url=url, known=True)

    try:
        session = ctx.scraper.open(extract_base(url), signal=signal)
        result = draft(url, ScraperFetcher(session=session), root)
    except Exception as e:
        logger.info(f"Could not draft a source for {host}: {e!r}")
        reason = explain(e, advise=ctx.scraper.advice) or str(e) or type(e).__name__
        return SourceDraft(host=host, url=url, text=blank(url), error=reason)

    if ctx.sources.known_source(result.host) and not again:
        return SourceDraft(host=result.host, url=result.url, known=True)
    return SourceDraft.model_validate(result.to_dict())


# ------------------------------------------------------------------ #
# Storing
# ------------------------------------------------------------------ #


def save_local(domain: str, content: str) -> type[Crawler]:
    """Keep *content* as this server's source for *domain*. Returns the crawler it describes."""
    file = _kept(domain)
    problems = check_spec(domain, content)
    if problems:
        raise ServerErrors.invalid_input.with_extra(problems[0].describe())
    try:
        parse_spec(ctx.config.crawler.spec_sources, domain, content)
    except Exception as e:
        raise ServerErrors.invalid_input.with_extra(e) from e

    _write(file, content)
    return _crawler_in(file)


def _write(file: Path, content: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    part = file.with_name(file.name + ".part")
    part.write_text(content, encoding="utf-8")
    os.replace(part, file)


def _kept(domain: str) -> Path:
    return ctx.config.crawler.local_edits / spec_file(domain)


def remove_local(domain: str) -> bool:
    """Forget the source this server uses for *domain*. False if it is not one kept here."""
    file = _kept(domain)
    if not file.is_file():
        return False
    file.unlink()
    return True


def load_local() -> Generator[type[Crawler], None, None]:
    """Every source kept here that still loads."""
    for file in sorted((ctx.config.crawler.local_edits / "specs").glob("*.yaml")):
        try:
            if _is_published(file):
                logger.info(f"Now published, dropping the local copy: {file.name}")
                file.unlink(missing_ok=True)
                continue
            yield _crawler_in(file)
        except Exception as e:
            logger.warning(f"\\[{file}] local source could not be loaded: {e!r}")


def _crawler_in(file: Path) -> type[Crawler]:
    content = file.read_text(encoding="utf-8")
    return parse_spec(ctx.config.crawler.spec_sources, file.stem, content, file)


def _is_published(file: Path) -> bool:
    name = file.relative_to(ctx.config.crawler.local_edits)
    root = ctx.config.crawler.spec_sources
    if root is None or not (root / name).is_file():
        return False
    published = (root / name).read_text(encoding="utf-8")
    return published.strip() == file.read_text(encoding="utf-8").strip()


# ------------------------------------------------------------------ #
# Turning off
# ------------------------------------------------------------------ #


def load_disabled_here() -> dict[str, str]:
    """The hosts an administrator turned off on this server, with the reason for each."""
    file = _disabled_file()
    if not file.is_file():
        return {}
    try:
        hosts = json.loads(file.read_text(encoding="utf-8"))
        return {str(host): str(reason) for host, reason in hosts.items()}
    except (OSError, ValueError, AttributeError) as e:
        logger.warning(f"Could not read which sources are turned off here: {e!r}")
        return {}


def save_disabled_here(hosts: dict[str, str]) -> None:
    """Remember *hosts* as all of those that are turned off on this server."""
    _write(_disabled_file(), json.dumps(hosts, indent=2, sort_keys=True, ensure_ascii=False))


def _disabled_file() -> Path:
    return ctx.config.crawler.local_edits / "disabled.json"
