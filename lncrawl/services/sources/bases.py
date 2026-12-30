"""The definitions that others extend, and the copies of them changed on this server.

A base serves no site itself. One kept here is read in place of the published one by every
definition that extends it, and is dropped once the same text has been published.
"""

from __future__ import annotations

from functools import lru_cache
import logging
import os
from pathlib import Path
import re
from typing import Any

import yaml

from ...context import ctx
from ...core import Crawler
from ...exceptions import ServerErrors
from ...server.models import SourceBase, SourceProblem
from .spec_tier import available, build_crawler

logger = logging.getLogger(__name__)

__all__ = [
    "base_code",
    "base_file",
    "check_base",
    "crawler_with_base",
    "get_base",
    "list_bases",
    "open_repository",
    "open_with_base",
    "prune_bases",
    "refuse_early",
    "remove_base",
    "save_base",
    "spec_root",
]

#: Every definition published so far is under a tenth of this.
MAX_SPEC_CHARS = 100_000

_BASE_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
_EXTENDS = re.compile(r"^extends:\s*['\"]?([^\s'\"#]+)", re.MULTILINE)


def base_file(name: str) -> str:
    """Where the base called *name* lives, relative to any copy of the definitions."""
    # It becomes a path on this machine and in a repository.
    if not _BASE_NAME.fullmatch(name):
        raise ServerErrors.invalid_input.with_extra(f"{name!r} is not the name of a base")
    return f"base/{name}.yaml"


def spec_root() -> Path:
    root = ctx.config.crawler.spec_sources
    if root is None or not available():
        raise ServerErrors.source_not_loaded.with_extra(
            "The declarative sources have not been downloaded yet"
        )
    return root


def refuse_early(content: str) -> list[SourceProblem]:
    """What makes a text not worth reading as a definition at all."""
    if len(content) > MAX_SPEC_CHARS:
        return [SourceProblem(message="This is too long to be a definition")]
    # A few nested aliases unfold into more than memory holds.
    try:
        for token in yaml.scan(content):
            if isinstance(token, yaml.AliasToken):
                mark = token.start_mark
                return [
                    SourceProblem(
                        line=mark.line + 1 if mark else None,
                        message="YAML aliases are not supported here",
                    )
                ]
    except yaml.YAMLError:
        pass  # reported with the other problems
    return []


# ------------------------------------------------------------------ #
# Reading
# ------------------------------------------------------------------ #


@lru_cache(1)
def _repository_class() -> Any:
    # Made on first use, because the interpreter is optional.
    from sourcelib.repository import Repository  # type: ignore[import-not-found]
    from sourcelib.spec.inherit import (  # type: ignore[import-not-found]
        MAX_DEPTH,
        ResolveError,
        merge,
    )
    from sourcelib.spec.layout import EXTENDABLE  # type: ignore[import-not-found]
    from sourcelib.spec.parse import parse_yaml  # type: ignore[import-not-found]

    class LocalRepository(Repository):
        """A checkout in which a base kept on this server is read before the published one.

        `extends` is followed here and not by the interpreter, which reads one folder only. The
        rules are the interpreter's own.

        A document that others extend is read once, because hundreds of sites share a few bases.
        So this is made anew for each use, and never kept.
        """

        __slots__ = ("_parents", "drafts", "local", "published", "used")

        def __init__(
            self,
            root: Path,
            local: Path,
            drafts: dict[str, str] | None = None,
            published: dict[str, str] | None = None,
        ) -> None:
            super().__init__(root)
            self.local = Path(local)
            #: Texts that are not saved anywhere yet, by where they would go.
            self.drafts = drafts or {}
            #: Texts of the files at *root* that were read already, by name.
            self.published = published or {}
            #: Every document that something read through this was found to extend.
            self.used: set[str] = set()
            self._parents: dict[str, tuple[str, dict]] = {}

        def _parent(self, reference: Any) -> tuple[str, dict]:
            """The name and the content of the document that *reference* names."""
            if not isinstance(reference, str):
                raise ResolveError("extends must name one document")
            if reference not in self._parents:
                name, text = self._find(reference)
                self._parents[reference] = name, parse_yaml(text)
            return self._parents[reference]

        def _find(self, reference: str) -> tuple[str, str]:
            if reference in self.published and reference not in self.drafts:
                is_base = reference.startswith("base/")
                if not (is_base and (self.local / reference).is_file()):
                    return reference, self.published[reference]

            root = self.root.resolve()
            target = (root / reference).resolve()
            if not target.is_relative_to(root):
                raise ResolveError(f"extends {reference!r} escapes the repository")
            parts = target.relative_to(root).parts
            if len(parts) < 2 or parts[0] not in EXTENDABLE:
                allowed = " or ".join(f"{name}/" for name in EXTENDABLE)
                raise ResolveError(f"extends {reference!r} must name a document in {allowed}")

            name = "/".join(parts)
            if name in self.drafts:
                return name, self.drafts[name]
            files = [self.local / name, target] if parts[0] == "base" else [target]
            for file in files:
                if file.is_file():
                    return name, file.read_text(encoding="utf-8")
            raise ResolveError(f"extends {reference!r} does not exist")

        def raw(self, path: Path, text: str | None = None) -> dict:
            if text is None:
                text = Path(path).read_text(encoding="utf-8")
            lineage: list[dict] = [parse_yaml(text)]
            chain = [str(path)]
            seen = {_name_of(Path(path))}
            while lineage[-1].get("extends"):
                reference = lineage[-1]["extends"]
                name, parent = self._parent(reference)
                if name in seen:
                    raise ResolveError(f"extends forms a cycle: {' -> '.join(chain)} -> {name}")
                seen.add(name)
                chain.append(name)
                if len(chain) - 1 > MAX_DEPTH:
                    raise ResolveError(
                        f"extends chain deeper than {MAX_DEPTH}: {' -> '.join(chain)}"
                    )
                self.used.add(name)
                lineage.append(parent)

            # From the root down. Merging upward from the child spends a null on the nearest base
            # that sets the key, and the value of the one above it comes back.
            merged = lineage.pop()
            while lineage:
                child = {k: v for k, v in lineage.pop().items() if k != "extends"}
                merged = merge(merged, child)  # makes a new one, and leaves the parent alone
            return merged

    return LocalRepository


def _name_of(path: Path) -> str:
    """`base/x.yaml` for a file of that name in any copy of the definitions."""
    return f"{path.parent.name}/{path.name}"


def open_repository(
    root: Path,
    drafts: dict[str, str] | None = None,
    published: dict[str, str] | None = None,
) -> Any:
    """The definitions at *root* as this server reads them: its own bases come first.

    *drafts* stand in for documents that are being edited, by where they would go. *published* are
    the texts of files that need not be opened again, by the same names.
    """
    return _repository_class()(root, ctx.config.crawler.local_edits, drafts, published)


def _kept(name: str) -> Path:
    return ctx.config.crawler.local_edits / base_file(name)


def _file(name: str) -> Path | None:
    """The file this server reads the base called *name* from."""
    for file in (_kept(name), spec_root() / base_file(name)):
        if file.is_file():
            return file
    return None


def base_code(name: str) -> str:
    file = _file(name)
    if file is None:
        raise ServerErrors.no_such_file.with_extra(base_file(name))
    return file.read_text(encoding="utf-8")


def _documents(root: Path, folder: str) -> dict[str, Path]:
    """Name -> file, for the documents of *folder* this server reads."""
    found: dict[str, Path] = {}
    # A copy kept here replaces the published one.
    for where in (root, ctx.config.crawler.local_edits):
        for path in sorted((where / folder).glob("*.yaml")):
            found[f"{folder}/{path.name}"] = path
    return found


def _users(root: Path) -> dict[str, list[Path]]:
    """Base -> the definitions of the sites that extend it, however far up."""
    specs = _documents(root, "specs")
    parents: dict[str, str] = {}
    for name, path in {**_documents(root, "base"), **specs}.items():
        try:
            found = _EXTENDS.search(path.read_text(encoding="utf-8"))
        except OSError:
            continue
        if found:
            parents[name] = found.group(1)

    users: dict[str, list[Path]] = {}
    for name, path in specs.items():
        seen = {name}
        parent = parents.get(name)
        while parent and parent not in seen:
            seen.add(parent)
            if parent.startswith("base/"):
                users.setdefault(parent, []).append(path)
            parent = parents.get(parent)
    return users


def _item(root: Path, name: str, users: list[Path]) -> SourceBase | None:
    file = _file(name)
    if file is None:
        return None
    found = _EXTENDS.search(file.read_text(encoding="utf-8"))
    return SourceBase(
        name=name,
        file_path=base_file(name),
        extends=found.group(1) if found else None,
        version=int(file.stat().st_mtime),
        hosts=sorted(path.stem for path in users),
        is_local=file == _kept(name),
        is_published=(root / base_file(name)).is_file(),
    )


def list_bases() -> list[SourceBase]:
    root = spec_root()
    users = _users(root)
    names = sorted(Path(name).stem for name in _documents(root, "base"))
    items = [_item(root, name, users.get(base_file(name), [])) for name in names]
    return [item for item in items if item is not None]


def get_base(name: str) -> SourceBase:
    root = spec_root()
    item = _item(root, name, _users(root).get(base_file(name), []))
    if item is None:
        raise ServerErrors.not_found.with_extra(base_file(name))
    return item


# ------------------------------------------------------------------ #
# Editing
# ------------------------------------------------------------------ #


def check_base(name: str, content: str) -> list[SourceProblem]:
    """Everything wrong with a base being edited: in it, then in the sites it would break."""
    file = base_file(name)
    early = refuse_early(content)
    if early:
        return early

    root = spec_root()
    edited = open_repository(root, {file: content})
    found = edited.problems(root / file, content)
    if found:
        problems = [SourceProblem(line=p.line, field=p.field, message=p.message) for p in found]
        return sorted(problems, key=lambda p: p.line or 0)

    # A site that reads now and would not with this text. One that is broken already says nothing
    # about the change.
    current = open_repository(root)
    broken: list[SourceProblem] = []
    for path in _users(root).get(file, []):
        after = edited.problems(path)
        if after and not current.problems(path):
            broken.append(SourceProblem(message=f"{path.stem} would stop working: {after[0]}"))
    return broken


def open_with_base(name: str, url: str, content: str) -> tuple[Any, Path]:
    """The definitions as they would be if *content* were the base called *name*.

    With the definition of the site at *url*, which has to extend that base and be readable. Raises
    a RuntimeError worded for whoever edits the base when it does not.
    """
    from sourcelib.repository import normalise_host  # type: ignore[import-not-found]

    file = base_file(name)
    root = spec_root()
    host = normalise_host(url)
    path = _documents(root, "specs").get(f"specs/{host}.yaml")
    if path is None:
        raise RuntimeError(f"{host} has no definition. Use a novel from a site that extends {file}")

    repository = open_repository(root, {file: content})
    problems = repository.problems(path)
    if problems:
        raise RuntimeError("\n".join(f"line {p.line}: {p}" if p.line else str(p) for p in problems))
    if file not in repository.used:
        raise RuntimeError(f"{host} does not extend {file}. Use a novel from a site that does")
    return repository, path


def crawler_with_base(name: str, url: str, content: str) -> type[Crawler]:
    """The crawler of the site at *url*, as it would be if *content* were the base called *name*."""
    repository, path = open_with_base(name, url, content)
    return build_crawler(repository.read(path), spec_root(), path.stem, path)


# ------------------------------------------------------------------ #
# Storing
# ------------------------------------------------------------------ #


def save_base(name: str, content: str) -> None:
    """Keep *content* as this server's base called *name*."""
    problems = check_base(name, content)
    if problems:
        raise ServerErrors.invalid_input.with_extra(problems[0].describe())
    file = _kept(name)
    file.parent.mkdir(parents=True, exist_ok=True)
    part = file.with_name(file.name + ".part")
    part.write_text(content, encoding="utf-8")
    os.replace(part, file)


def remove_base(name: str) -> bool:
    """Forget the base kept here under *name*. False if there is none."""
    file = _kept(name)
    if not file.is_file():
        return False
    file.unlink()
    return True


def prune_bases() -> None:
    """Drop every base kept here whose text has been published since."""
    root = ctx.config.crawler.spec_sources
    if root is None:
        return
    for file in sorted((ctx.config.crawler.local_edits / "base").glob("*.yaml")):
        published = root / "base" / file.name
        try:
            same = published.read_text(encoding="utf-8").strip() == file.read_text("utf-8").strip()
        except OSError:
            continue
        if same:
            logger.info(f"Now published, dropping the local copy: {file.name}")
            file.unlink(missing_ok=True)
