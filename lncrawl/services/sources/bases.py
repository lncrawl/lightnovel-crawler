"""The definitions that others extend, and the copies of them changed on this server.

A base serves no site itself. One kept here is read in place of the published one by every
definition that extends it, and is dropped once the same text has been published.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
import re
from typing import Any, NamedTuple

import yaml

from ...context import ctx
from ...exceptions import ServerErrors
from ...server.models import SourceBase, SourceProblem
from ..crawling.crawler import Crawler
from .spec_tier import build_crawler

logger = logging.getLogger(__name__)

__all__ = [
    "base_code",
    "base_file",
    "base_files",
    "check_base",
    "crawler_with_base",
    "get_base",
    "list_bases",
    "open_repository",
    "open_with_base",
    "prune_bases",
    "read_documents",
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
    if root is None:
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


def open_repository(
    root: Path,
    drafts: dict[str, str] | None = None,
    published: dict[str, str] | None = None,
) -> Any:
    """The definitions at *root* as this server reads them: its own bases come first.

    *drafts* stand in for documents that are being edited, by where they would go. *published* are
    the texts of files that need not be opened again, by the same names.
    """
    from sourcelib.repository import LayeredRepository

    return LayeredRepository(root, ctx.config.crawler.local_edits, drafts, published)


class Document(NamedTuple):
    path: Path
    date: int
    text: str


def read_documents(root: Path) -> dict[str, Document]:
    """Name -> text, for every definition and base this server reads."""
    from sourcelib.release import Release

    # Not from the files of a release, as there are hundreds
    texts = Release(root).texts()
    if texts is None:
        found = _files_in(root)
    else:
        found = {name: Document(root / name, date, text) for name, (date, text) in texts.items()}
    # A copy kept here replaces the published one.
    return found | _files_in(ctx.config.crawler.local_edits)


def _files_in(root: Path) -> dict[str, Document]:
    return {
        f"{folder}/{path.name}": Document(path, int(path.stat().st_mtime), _text_of(path))
        for folder in ("base", "specs")
        for path in sorted((root / folder).glob("*.yaml"))
    }


def _text_of(file: Path) -> str:
    # A damaged file is shown as it is, so that it can be repaired or removed
    return file.read_text(encoding="utf-8", errors="replace")


def _kept(name: str) -> Path:
    return ctx.config.crawler.local_edits / base_file(name)


def _find(name: str) -> Path | None:
    """The file this server reads the document called *name* from, such as `base/x.yaml`."""
    for root in (ctx.config.crawler.local_edits, spec_root()):
        if (root / name).is_file():
            return root / name
    return None


def base_code(name: str) -> str:
    file = _find(base_file(name))
    if file is None:
        raise ServerErrors.no_such_file.with_extra(base_file(name))
    return _text_of(file)


def base_files(documents: dict[str, Document]) -> list[str]:
    return sorted(
        (name for name in documents if name.startswith("base/")),
        key=lambda name: Path(name).stem,
    )


def _users(documents: dict[str, Document]) -> dict[str, list[str]]:
    """Base -> the definitions of the sites that extend it, however far up."""
    parents: dict[str, str] = {}
    for name, document in documents.items():
        found = _EXTENDS.search(document.text)
        if found:
            parents[name] = found.group(1)

    users: dict[str, list[str]] = {}
    for name in documents:
        if not name.startswith("specs/"):
            continue
        seen = {name}
        parent = parents.get(name)
        while parent and parent not in seen:
            seen.add(parent)
            if parent.startswith("base/"):
                users.setdefault(parent, []).append(name)
            parent = parents.get(parent)
    return users


def list_bases() -> list[SourceBase]:
    root = spec_root()
    documents = read_documents(root)
    users = _users(documents)
    items: list[SourceBase] = []
    for file in base_files(documents):
        path, date, text = documents[file]
        found = _EXTENDS.search(text)
        items.append(
            SourceBase(
                name=path.stem,
                file_path=file,
                extends=found.group(1) if found else None,
                version=date,
                hosts=sorted(Path(user).stem for user in users.get(file, [])),
                is_local=path != root / file,
                is_published=(root / file).is_file(),
            )
        )
    return items


def get_base(name: str) -> SourceBase:
    file = base_file(name)
    for item in list_bases():
        if item.file_path == file:
            return item
    raise ServerErrors.not_found.with_extra(file)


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
    documents = read_documents(root)
    broken: list[SourceProblem] = []
    for user in _users(documents).get(file, []):
        path, _, text = documents[user]
        after = edited.problems(path, text)
        if after and not current.problems(path, text):
            broken.append(SourceProblem(message=f"{path.stem} would stop working: {after[0]}"))
    return broken


def open_with_base(name: str, url: str, content: str) -> tuple[Any, Path]:
    """The definitions as they would be if *content* were the base called *name*.

    With the definition of the site at *url*, which has to extend that base and be readable. Raises
    a RuntimeError worded for whoever edits the base when it does not.
    """
    from sourcelib.repository import normalise_host

    file = base_file(name)
    root = spec_root()
    host = normalise_host(url)
    path = _find(f"specs/{host}.yaml")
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
            if published.read_text(encoding="utf-8").strip() == file.read_text("utf-8").strip():
                logger.info(f"Now published, dropping the local copy: {file.name}")
                file.unlink(missing_ok=True)
        except FileNotFoundError:
            pass  # only this server has it
        except (OSError, ValueError) as e:
            logger.warning(f"\\[{file}] local base could not be read: {e!r}")
