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
from ...utils.event_lock import EventLock

logger = logging.getLogger(__name__)

__all__ = ["install_specs", "sync_specs"]

PUBLISHED = "https://lncrawl.github.io/sources/"

# Seconds to look for a newer release when there is one to work with. Every command waits for it.
CHECK_LIMIT = 5.0


def sync_specs(target: Path, signal: Event, lock: EventLock) -> bool:
    """Bring *target* up to date with the latest release. True if anything changed.

    *lock* is held while *target* is in use, and not during a download.
    """
    from sourcelib.release import ARCHIVE, VERSION, Release

    release = Release(target)
    answer = ctx.http.get(
        PUBLISHED + VERSION,
        signal,
        time_limit=CHECK_LIMIT if release.tag else None,
    )
    with lock:
        held = release.tag
        if answer.decode("utf-8", "replace").strip() == held and release.is_whole():
            return False
    archive = ctx.http.get(PUBLISHED + ARCHIVE, signal)
    with lock:
        if signal.is_set() or release.tag != held:
            return False  # another thread has installed one meanwhile
        return install_specs(BytesIO(archive), target)


def install_specs(archive: Path | BinaryIO, target: Path) -> bool:
    """Make *target* the release in *archive*. True if that changed anything."""
    from sourcelib.release import Release

    done = Release(target).install(archive)
    logger.info(f"Declarative sources {done.tag}: {done.updated} updated, {done.removed} removed")
    return done.changed
