"""Keeping a local copy of the published declarative sources.

The definitions repository publishes a manifest naming every file with its digest, so one small
request answers whether anything changed. Hooks are Python and run in this process, so the
publisher is trusted. The digests catch a damaged or half-deployed copy, not a compromised one.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import logging
import os
from pathlib import Path, PurePosixPath
import sys
from threading import Event
from typing import Any
from zipfile import ZipFile

from scraper import extract_host
import yaml

from ...context import ctx

logger = logging.getLogger(__name__)

__all__ = ["load_dates", "load_disabled", "sync_specs", "unpack_specs"]

PUBLISHED = "https://lncrawl.github.io/sources/"
DOWNLOADS = 8

#: Kept next to the files, because it is what says why a site is turned off.
MANIFEST = "manifest.json"

#: What is kept, and the only file type each folder may hold. Ordered so that a spec is written
#: after the base and hooks it needs.
FOLDERS = {"hooks": ".py", "base": ".yaml", "specs": ".yaml"}


def sync_specs(target: Path, signal: Event) -> bool:
    """Bring *target* up to date with what is published. True if any file changed.

    All or nothing: a spec read against an older version of its base fails in ways that look like
    a broken site, so nothing is written until every download has arrived intact.
    """
    manifest = ctx.http.get(PUBLISHED + MANIFEST, signal)
    wanted = _wanted(json.loads(manifest))
    changed = [name for name, sha in wanted.items() if _digest(target / name) != sha]
    removed = [name for name in _present(target) if name not in wanted]
    if not changed and not removed and _digest(target / MANIFEST) == _sha(manifest):
        return False

    def download(name: str) -> bytes:
        content = ctx.http.get(PUBLISHED + name, signal)
        if _sha(content) != wanted[name]:
            raise ValueError(f"{name} does not match its published digest")
        return content

    with ThreadPoolExecutor(DOWNLOADS) as pool:
        contents = dict(zip(changed, pool.map(download, changed), strict=True))
    if signal.is_set():
        return False

    for name in sorted(contents, key=_write_order):
        _write(target / name, contents[name])
    for name in removed:
        (target / name).unlink(missing_ok=True)
    _write(target / MANIFEST, manifest)
    _forget_hooks(target)
    logger.info(f"Declarative sources: {len(changed)} updated, {len(removed)} removed")
    return True


def unpack_specs(archive: Path, target: Path) -> None:
    """Fill an empty *target* from the copy this build carries. The next sync brings it up to date."""
    with ZipFile(archive) as bundle:
        manifest = bundle.read(MANIFEST)
        wanted = _wanted(json.loads(manifest))
        contents = {name: bundle.read(name) for name in wanted}
    for name in sorted(contents, key=_write_order):
        _write(target / name, contents[name])
    _write(target / MANIFEST, manifest)
    logger.info(f"Declarative sources: {len(contents)} files unpacked from this build")


def load_disabled(root: Path | None) -> dict[str, str]:
    """Host -> why, for every site the definitions repository at *root* has turned off."""
    if root is None:
        return {}
    try:
        manifest = json.loads((root / MANIFEST).read_bytes())
        return {host: entry["reason"] for host, entry in manifest["disabled"].items()}
    except FileNotFoundError:
        pass
    except (ValueError, KeyError) as e:
        logger.warning(f"Could not read why sites are turned off: {e!r}")
        return {}

    # A checkout has no manifest, only the files it is built from.
    disabled: dict[str, str] = {}
    for path in sorted((root / "disabled").glob("*.yaml")):
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            disabled[extract_host(document["base_url"])] = str(document["disabled"])
        except Exception as e:
            logger.warning(f"\\[{path}] could not be read: {e!r}")
    return disabled


def load_dates(root: Path | None) -> dict[str, int]:
    """Host -> when its definition last changed, in UNIX seconds, where the manifest says so."""
    if root is None:
        return {}
    try:
        manifest = json.loads((root / MANIFEST).read_bytes())
        return {
            host: int(entry["updated"])
            for group in ("specs", "disabled")
            for host, entry in manifest[group].items()
            if "updated" in entry
        }
    except FileNotFoundError:
        return {}  # a checkout, whose files are dated by whoever works on them
    except (ValueError, KeyError, TypeError) as e:
        logger.warning(f"Could not read when the sources changed: {e!r}")
        return {}


def _wanted(manifest: dict[str, Any]) -> dict[str, str]:
    """Relative path -> digest, for every file the manifest says to keep."""
    listed = {
        entry["file"]: entry["sha"]
        for group in ("specs", "bases")
        for entry in manifest[group].values()
    }
    listed.update({name: entry["sha"] for name, entry in manifest["hooks"].items()})
    for name in listed:
        _check_name(name)
    if not manifest["specs"]:
        raise ValueError("the published manifest lists no sources")
    return listed


def _check_name(name: str) -> None:
    """Refuse a path that would be written anywhere but in its own folder."""
    path = PurePosixPath(name)
    if (
        "\\" in name
        or ":" in name
        or ".." in path.parts
        or len(path.parts) < 2
        or FOLDERS.get(path.parts[0]) != path.suffix
    ):
        raise ValueError(f"unexpected file in the published manifest: {name!r}")


def _write_order(name: str) -> tuple[int, str]:
    return list(FOLDERS).index(name.split("/", 1)[0]), name


def _present(target: Path) -> list[str]:
    return [
        path.relative_to(target).as_posix()
        for folder, suffix in FOLDERS.items()
        for path in (target / folder).rglob(f"*{suffix}")
    ]


def _digest(path: Path) -> str | None:
    try:
        return _sha(path.read_bytes())
    except OSError:
        return None


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_bytes(content)
    os.replace(part, path)


def _forget_hooks(target: Path) -> None:
    """Let the next crawl import the new hooks. One hook imports another through `hooks.*`."""
    root = target.resolve()
    for name, module in list(sys.modules.items()):
        if name != "hooks" and not name.startswith("hooks."):
            continue
        places = [getattr(module, "__file__", None), *getattr(module, "__path__", [])]
        if any(place and Path(place).resolve().is_relative_to(root) for place in places):
            del sys.modules[name]
