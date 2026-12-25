"""Sources an administrator added or edited on this server.

They are kept apart from the synced copies, which the next sync would overwrite, and they serve
their hosts ahead of both tiers: somebody chose them for this server, whatever is published. A copy
is dropped once the same text has been published, so that later fixes arrive again.
"""

from __future__ import annotations

from collections.abc import Generator
import logging
import os
from pathlib import Path
from typing import Any

from scraper import extract_base, extract_host
import yaml

from ...context import ctx
from ...core import Crawler
from ...exceptions import ServerErrors
from ...server.models import SourceDraft, SourceItem, SourceProblem
from .helper import import_crawlers
from .spec_tier import available, is_spec, parse_spec

logger = logging.getLogger(__name__)

__all__ = [
    "check_spec",
    "draft_source",
    "load_local",
    "remove_local",
    "save_local",
    "spec_file",
    "spec_schema",
]

#: Every definition published so far is under a tenth of this.
MAX_SPEC_CHARS = 100_000


def spec_file(host: str) -> str:
    """Where the definition of *host* lives, relative to any copy of the definitions."""
    from sourcelib.repository import normalise_host  # type: ignore[import-not-found]

    name = normalise_host(host)
    # It becomes a path on this machine and in a repository.
    if not name or not all(part.replace("-", "").isalnum() for part in name.split(".")):
        raise ServerErrors.invalid_url.with_extra(host)
    return f"specs/{name}.yaml"


def _root() -> Path:
    root = ctx.config.crawler.spec_sources
    if root is None or not available():
        raise ServerErrors.source_not_loaded.with_extra(
            "The declarative sources have not been downloaded yet"
        )
    return root


# ------------------------------------------------------------------ #
# Editing
# ------------------------------------------------------------------ #


def check_spec(host: str, content: str) -> list[SourceProblem]:
    """Everything wrong with a definition being edited, in the order of its lines."""
    from sourcelib.repository import Repository  # type: ignore[import-not-found]

    if len(content) > MAX_SPEC_CHARS:
        return [SourceProblem(message="This is too long to be a definition")]
    alias = _first_alias(content)
    if alias is not None:
        return [SourceProblem(line=alias, message="YAML aliases are not supported here")]

    root = _root()
    found = Repository(root).problems(root / spec_file(host), content)
    problems = [SourceProblem(line=p.line, field=p.field, message=p.message) for p in found]
    return sorted(problems, key=lambda p: p.line or 0)


def _first_alias(content: str) -> int | None:
    """The line of the first alias. A few nested ones unfold into more than memory holds."""
    try:
        for token in yaml.scan(content):
            if isinstance(token, yaml.AliasToken):
                return token.start_mark.line + 1
    except yaml.YAMLError:
        pass  # reported with the other problems
    return None


def spec_schema() -> dict[str, Any]:
    """The JSON Schema of a definition, with the bases that can be extended here."""
    from sourcelib.spec.schema import build  # type: ignore[import-not-found]

    schema = build()
    bases = _bases()
    schema["properties"]["extends"]["examples"] = list(bases)
    # An unknown keyword is ignored by a validator. The editor suggests what a base already has.
    schema["x-bases"] = bases
    return schema


def _bases() -> dict[str, dict[str, list[str]]]:
    """Every base, with the names of the pipes and vars a definition gets by extending it."""
    from sourcelib.repository import Repository  # type: ignore[import-not-found]

    root = _root()
    repository = Repository(root)
    found: dict[str, dict[str, list[str]]] = {}
    for path in sorted((root / "base").glob("*.yaml")):
        try:
            document = repository.raw(path)
        except Exception as e:
            logger.warning("Failed to read %s: %r", path.name, e)
            continue
        found[f"base/{path.name}"] = {
            key: list(document.get(key) or {}) for key in ("pipes", "vars")
        }
    return found


def draft_source(url: str) -> SourceDraft:
    """A definition for the site at *url*, which should be one of its novels.

    Always gives something to start from: when no base reads the site, a blank definition.
    """
    from sourcelib.net.scraper import ScraperFetcher, describe_failure  # type: ignore
    from sourcelib.tools.draft import blank, draft  # type: ignore[import-not-found]

    ctx.sources.ensure_load()
    root = _root()
    host = Path(spec_file(extract_host(url))).stem
    if host in ctx.sources.sources:
        return SourceDraft(host=host, url=url, known=True)

    try:
        session = ctx.scraper.open(extract_base(url))
        result = draft(url, ScraperFetcher(session=session), root)
    except Exception as e:
        logger.info(f"Could not draft a source for {host}: {e!r}")
        reason = "; ".join(describe_failure(e, url))
        return SourceDraft(host=host, url=url, text=blank(url), error=reason)

    if result.host in ctx.sources.sources:
        return SourceDraft(host=result.host, url=result.url, known=True)
    return SourceDraft.model_validate(result.to_dict())


# ------------------------------------------------------------------ #
# Storing
# ------------------------------------------------------------------ #


def save_local(domain: str, content: str, current: SourceItem | None) -> list[type[Crawler]]:
    """Keep *content* as this server's source for *domain*. Returns the crawlers in it."""
    from .tester import parse_content

    name = _file_for(domain, content, current)
    if is_spec(content):
        problems = check_spec(domain, content)
        if problems:
            raise ServerErrors.invalid_input.with_extra(problems[0].describe())
    try:
        parse_content(f"https://{domain}/", content)
    except Exception as e:
        raise ServerErrors.invalid_input.with_extra(e) from e

    file = ctx.config.crawler.local_edits / name
    file.parent.mkdir(parents=True, exist_ok=True)
    part = file.with_name(file.name + ".part")
    part.write_text(content, encoding="utf-8")
    os.replace(part, file)
    return list(_crawlers_in(file))


def _file_for(domain: str, content: str, current: SourceItem | None) -> str:
    if is_spec(content):
        return spec_file(domain)
    if current is None or not current.file_path.endswith(".py"):
        raise ServerErrors.invalid_input.with_extra(
            "A new source has to be a definition, starting with `spec: 1`"
        )
    return current.file_path


def remove_local(domain: str, current: SourceItem | None) -> bool:
    """Forget the source this server uses for *domain*. False if it is not one kept here."""
    names = {spec_file(domain)}
    if current is not None:
        names.add(current.file_path)
    files = [ctx.config.crawler.local_edits / name for name in names]
    kept = [file for file in files if file.is_file()]
    for file in kept:
        file.unlink()
    return bool(kept)


def load_local() -> Generator[type[Crawler], None, None]:
    """Every source kept here that still loads."""
    root = ctx.config.crawler.local_edits
    # A host may have both, and then the definition was the later choice. The last one loaded wins.
    for file in [*sorted(root.glob("sources/**/*.py")), *sorted(root.glob("specs/*.yaml"))]:
        if _is_published(file):
            logger.info(f"Now published, dropping the local copy: {file.name}")
            file.unlink(missing_ok=True)
            continue
        try:
            yield from _crawlers_in(file)
        except Exception as e:
            logger.warning(f"\\[{file}] local source could not be loaded: {e!r}")


def _crawlers_in(file: Path) -> Generator[type[Crawler], None, None]:
    if file.suffix == ".yaml":
        content = file.read_text(encoding="utf-8")
        yield parse_spec(ctx.config.crawler.spec_sources, file.stem, content, file)
    else:
        yield from import_crawlers(file, strict=True)


def _is_published(file: Path) -> bool:
    name = file.relative_to(ctx.config.crawler.local_edits)
    if file.suffix == ".yaml":
        roots = [ctx.config.crawler.spec_sources]
    else:
        roots = [
            ctx.config.crawler.user_sources.parent,
            ctx.config.crawler.local_sources.parent,
        ]
    # The first copy that exists is the one that would serve the host.
    for root in roots:
        if root is not None and (root / name).is_file():
            published = (root / name).read_text(encoding="utf-8")
            return published.strip() == file.read_text(encoding="utf-8").strip()
    return False
