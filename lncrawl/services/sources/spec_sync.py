"""Keeping a local copy of the published declarative sources.

Every release of the definitions repository publishes its tag, and one archive with all of its
files. The tag is a few bytes and says whether there is anything new. The archive is one request,
where a request for each file took minutes. Its manifest names every file with its digest, so only
what changed is written.

The definitions are also kept together in one file, which is what a reload reads. After every call to
the system, Python waits for its turn again. While crawls are running, that makes reading hundreds of
small files take minutes.

Hooks are Python and run in this process, so the publisher is trusted. The digests catch a damaged
copy, not a compromised one.
"""

from __future__ import annotations

import hashlib
from io import BytesIO
import json
import logging
import os
from pathlib import Path, PurePosixPath
import sys
from threading import Event
from typing import Any
from zipfile import BadZipFile, ZipFile

from scraper import extract_host
import yaml

from ...context import ctx

logger = logging.getLogger(__name__)

__all__ = [
    "load_dates",
    "load_disabled",
    "load_release",
    "read_bundle",
    "sync_specs",
    "unpack_specs",
]

PUBLISHED = "https://lncrawl.github.io/sources/"

#: The tag of the latest release, such as `v0.2.0`. Also in the archive, and kept next to the files.
RELEASE = "VERSION"
ARCHIVE = "sources.zip"

#: Kept next to the files, because it is what says why a site is turned off.
MANIFEST = "manifest.json"

#: The date and the text of every definition and base, and the digest of the manifest they belong to.
BUNDLE = "bundle.json"

#: What is kept, and the only file type each folder may hold. Ordered so that a spec is written
#: after the base and hooks it needs.
FOLDERS = {"hooks": ".py", "base": ".yaml", "specs": ".yaml"}

#: Target -> digest of the manifest that its files were compared with. Once per process is enough to
#: find a damaged copy, and it reads every file.
_checked: dict[Path, str] = {}


def sync_specs(target: Path, signal: Event) -> bool:
    """Bring *target* up to date with the latest release. True if anything changed.

    All or nothing: a spec read against an older version of its base fails in ways that look like
    a broken site, so nothing is written until the whole release has arrived intact.
    """
    latest = ctx.http.get(PUBLISHED + RELEASE, signal).strip()
    if latest == _release(target) and _is_whole(target):
        return False
    archive = ctx.http.get(PUBLISHED + ARCHIVE, signal)
    if signal.is_set():
        return False
    return _install(BytesIO(archive), target)


def unpack_specs(archive: Path, target: Path) -> None:
    """Fill an empty *target* from the copy this build carries. The next sync brings it up to date."""
    _install(archive, target)


def _install(archive: Path | BytesIO, target: Path) -> bool:
    """Make *target* the release in *archive*. True if that changed anything."""
    try:
        with ZipFile(archive) as bundle:
            release = bundle.read(RELEASE)
            manifest = bundle.read(MANIFEST)
            wanted = _wanted(json.loads(manifest))
            held = _held(target)
            # A file that is the same keeps its date, which is the version of its source.
            changed = [name for name, sha in wanted.items() if held.get(name) != sha]
            contents = {name: bundle.read(name) for name in changed}
    except (BadZipFile, KeyError) as e:
        raise ValueError(f"the published archive is damaged: {e}") from e
    for name, content in contents.items():
        if _sha(content) != wanted[name]:
            raise ValueError(f"{name} does not match its published digest")

    removed = [name for name in held if name not in wanted]
    is_new = bool(changed or removed) or _digest(target / MANIFEST) != _sha(manifest)
    is_checked = _checked.pop(target, None) is not None  # and not again until all is written
    bundle = (read_bundle(target) if is_checked else None) or {}
    for name in sorted(contents, key=_write_order):
        _write(target / name, contents[name])
    for name in removed:
        (target / name).unlink(missing_ok=True)
    _write(target / MANIFEST, manifest)
    kept = {name: entry for name, entry in bundle.items() if name not in contents}
    _write_bundle(target, manifest, wanted, kept, contents)
    _checked[target] = _sha(manifest)
    # Last, and from the archive: a cache can still hold the archive of the release before, and
    # then the next check has to try again. The date of the file is when this release came.
    if release.strip() != _release(target):
        _write(target / RELEASE, release)
    if changed or removed:
        _forget_hooks(target)
    logger.info(
        f"Declarative sources {release.decode().strip()}: "
        f"{len(changed)} updated, {len(removed)} removed"
    )
    return is_new


def load_release(root: Path | None) -> tuple[str, int] | None:
    """The tag of the release at *root*, and when it came to this machine, in UNIX seconds.

    None for a checkout, which has no file that says so.
    """
    tag = _release(root) if root is not None else None
    if root is None or not tag:
        return None
    return tag.decode("utf-8", "replace"), int((root / RELEASE).stat().st_mtime)


def _release(target: Path) -> bytes | None:
    """The tag of the release that *target* holds."""
    try:
        return (target / RELEASE).read_bytes().strip()
    except OSError:
        return None


def _is_whole(target: Path) -> bool:
    """Whether *target* holds exactly the files of its manifest, all of them undamaged."""
    try:
        manifest = (target / MANIFEST).read_bytes()
        wanted = _wanted(json.loads(manifest))
    except (OSError, ValueError, KeyError):
        return False
    if _checked.get(target) == _sha(manifest):
        return True
    if _held(target) != wanted:
        return False
    # Made anew, because nothing says that the one there is undamaged.
    _write_bundle(target, manifest, wanted, {}, {})
    _checked[target] = _sha(manifest)
    return True


def _held(target: Path) -> dict[str, str]:
    """Relative path -> digest, for every file in *target*."""
    try:
        manifest = (target / MANIFEST).read_bytes()
        if _checked.get(target) == _sha(manifest):
            return _wanted(json.loads(manifest))
    except (OSError, ValueError, KeyError):
        pass
    digests = {name: _digest(target / name) for name in _present(target)}
    return {name: digest or "" for name, digest in digests.items()}


def read_bundle(root: Path) -> dict[str, tuple[int, str]] | None:
    """Relative path -> date and text, for every definition and base at *root*.

    None where the files have to be read: in a checkout, or when they are of another release.
    """
    if (root / ".git").exists():
        return None
    try:
        bundle = json.loads((root / BUNDLE).read_bytes())
        if bundle["manifest"] != _digest(root / MANIFEST):
            return None
        return {name: (int(date), text) for name, (date, text) in bundle["files"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _write_bundle(
    target: Path,
    manifest: bytes,
    wanted: dict[str, str],
    kept: dict[str, tuple[int, str]],
    written: dict[str, bytes],
) -> None:
    """Put the definitions in one file. What is in *kept* or was just *written* is not read again."""
    files: dict[str, tuple[int, str]] = {}
    for name in sorted(wanted):
        if not name.endswith(".yaml"):
            continue
        if name in kept:
            files[name] = kept[name]
            continue
        path = target / name
        text = written[name] if name in written else path.read_bytes()
        files[name] = int(path.stat().st_mtime), text.decode("utf-8")
    content = json.dumps({"manifest": _sha(manifest), "files": files})
    _write(target / BUNDLE, content.encode())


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
    stale: list[str] = []
    for name, module in list(sys.modules.items()):
        if name != "hooks" and not name.startswith("hooks."):
            continue
        try:
            # a namespace package's path looks its parent up in sys.modules when read
            places = [getattr(module, "__file__", None), *getattr(module, "__path__", [])]
        except KeyError:
            stale.append(name)
            continue
        if any(place and Path(place).resolve().is_relative_to(root) for place in places):
            stale.append(name)
    for name in stale:
        sys.modules.pop(name, None)
