"""Keeping a local copy of the published definitions.

Every release of the definitions repository publishes its tag, and one archive with all of its
files. The tag is a few bytes and says whether there is anything new. The archive is one request,
where a request for each file took minutes. What is done with it is in `sourcelib.release`.
"""

from __future__ import annotations

from io import BytesIO
import logging
from pathlib import Path
from threading import Event
from typing import BinaryIO

from ...context import ctx

logger = logging.getLogger(__name__)

__all__ = ["install_specs", "sync_specs"]

PUBLISHED = "https://lncrawl.github.io/sources/"


def sync_specs(target: Path, signal: Event) -> bool:
    """Bring *target* up to date with the latest release. True if anything changed."""
    from sourcelib.release import ARCHIVE, VERSION, Release  # type: ignore[import-not-found]

    release = Release(target)
    latest = ctx.http.get(PUBLISHED + VERSION, signal).decode("utf-8", "replace").strip()
    if latest == release.tag and release.is_whole():
        return False
    archive = ctx.http.get(PUBLISHED + ARCHIVE, signal)
    if signal.is_set():
        return False
    return install_specs(BytesIO(archive), target)


def install_specs(archive: Path | BinaryIO, target: Path) -> bool:
    """Make *target* the release in *archive*. True if that changed anything."""
    from sourcelib.release import Release  # type: ignore[import-not-found]

    done = Release(target).install(archive)
    logger.info(f"Declarative sources {done.tag}: {done.updated} updated, {done.removed} removed")
    return done.changed
