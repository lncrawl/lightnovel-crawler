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
from .spec_sync import read_bundle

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


def build_crawler(
    spec: Any, root: Path, host: str, path: Path, version: int | None = None
) -> type[Crawler]:
    """The crawler of *host*: a SpecCrawler with what is known about it before it runs.

    *version* is the date of the file at *path*, where that is known already.
    """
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
            "version": _mtime(path) if version is None else version,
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

    from sourcelib.repository import normalise_host  # type: ignore[import-not-found]

    from .bases import open_repository

    root = Path(root)
    # Not `Registry.load`, which opens every file. See spec_sync.py for what that costs.
    bundle = read_bundle(root)
    if bundle is None:
        files = [(path, None, None) for path in sorted((root / "specs").glob("*.yaml"))]
    else:
        files = [
            (root / name, date, text)
            for name, (date, text) in bundle.items()
            if name.startswith("specs/")
        ]
    published = {name: text for name, (_, text) in (bundle or {}).items()}
    repository = open_repository(root, published=published)

    built: dict[str, type[Crawler]] = {}
    for path, version, text in files:
        try:
            spec = repository.read(path, text)
            host = normalise_host(str(spec.base_url or ""))
            if host != path.stem:
                raise ValueError(f"base_url is for {host!r}")
            built[host] = build_crawler(spec, root, host, path, version)
        except Exception as error:
            logger.warning(f"\\[{path}] spec could not be loaded: {error!r}")
    return built
