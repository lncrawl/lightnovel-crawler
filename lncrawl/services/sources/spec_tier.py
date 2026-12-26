"""Finding the declarative specs and turning each into a crawler for its host.

What such a crawler does is in core/spec.py. This module decides which there are, and gives each
one what the registry reads from a class.

The import of the interpreter is lazy and optional on purpose: a missing one means no spec tier,
not a broken application.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
import re
from typing import Any

from ...core import Crawler
from ...core.spec import SpecCrawler

logger = logging.getLogger(__name__)

__all__ = ["available", "is_spec", "load_specs", "parse_spec"]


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


def build_crawler(spec: Any, root: Path, host: str, path: Path) -> type[Crawler]:
    """The crawler of *host*: a SpecCrawler with what is known about it before it runs."""
    from sourcelib.spec.validate import capabilities  # type: ignore[import-not-found]

    can = capabilities(spec, set(spec.hooks) if isinstance(spec.hooks, dict) else set())
    return type(
        f"Spec_{host.replace('.', '_').replace('-', '_')}",
        (SpecCrawler,),
        {
            "__module__": __name__,  # or it would be `abc`, where the metaclass is
            "spec": spec,
            "root": root,
            "base_url": [str(spec.base_url)],
            # Never left empty: the index derives a language from the file path when a crawler
            # declares none, which for a spec would yield its filename. Detection at crawl time
            # overrides this anyway (source format section 7.4).
            "language": spec.language or "en",
            "has_mtl": spec.has_mtl,
            "has_manga": spec.has_manga,
            "request_rate_limit": spec.rate_limit,
            "chapters_per_volume": spec.chapters_per_volume,
            "is_disabled": bool(spec.disabled),
            "disable_reason": spec.disabled or "",
            # Derived rather than declared, so a flag cannot drift from what resolves.
            "can_search": can["can_search"],
            "can_login": can["can_login"],
            # The registry expects what `extract_crawlers` sets on an imported .py crawler. A
            # spec is not imported, so they are set here rather than discovered.
            "__id__": hashlib.md5(f"spec:{host}".encode()).hexdigest(),
            "__file__": str(path),
            # An integer, because the index casts it. A content digest arrives with the manifest,
            # and the value stamped on stored content is already normalised to a string in
            # core/tiers.py.
            "version": _mtime(path),
        },
    )


def is_spec(content: str) -> bool:
    """Whether *content* is a definition rather than a Python crawler."""
    return re.search(r"^spec:\s*\d", content, re.MULTILINE) is not None


def parse_spec(
    root: Path | None, host: str, content: str, file: Path | None = None
) -> type[Crawler]:
    """A Crawler for a definition that is not among the published ones, such as one being edited.

    The hooks it names are still read from *root*, and so are its bases unless this server keeps
    its own. *file* is where the content is kept, if it is.
    """
    if root is None:
        raise RuntimeError("The declarative sources have not been downloaded yet")
    if not available():
        raise RuntimeError(_requirement_hint())

    from sourcelib.repository import normalise_host  # type: ignore[import-not-found]

    from .bases import open_repository

    host = normalise_host(host)
    repository = open_repository(root)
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

    from .bases import open_repository

    registry = Registry.load(open_repository(Path(root)))
    for path, reason in registry.problems:
        logger.warning(f"\\[{path}] spec could not be read: {reason}")

    built: dict[str, type[Crawler]] = {}
    for entry in registry.served:
        try:
            built[entry.host] = build_crawler(entry.spec, Path(root), entry.host, entry.path)
        except Exception as error:
            logger.warning(f"\\[{entry.path}] spec could not be loaded: {error!r}")
    return built
