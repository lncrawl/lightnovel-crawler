"""Work that goes through many files, in a process of its own (`run_apart`).

Python lets go of its lock for each file it asks about, and a thread then waits for the busy
ones to hand it back. While the server crawls, that wait is hundreds of times longer than the
file takes, so a walk that needs seconds needs hours.

Import only the standard library here, as the new process loads this module at its start.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field
import heapq
import os
import shutil
import signal
import time
import traceback
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from multiprocessing.connection import Connection
    from threading import Event

Send = Callable[[Any], None]

_KINDS = ("chapters", "images", "artifacts")
_REPORT_INTERVAL = 0.5
_STOP_INTERVAL = 0.2


@dataclass
class FolderSize:
    """Bytes in the folder of one novel, or in all of them."""

    id: str = ""
    chapters: int = 0
    images: int = 0
    artifacts: int = 0
    other: int = 0
    total: int = 0


@dataclass
class Measured:
    """What the first *count* of *total* folders add up to."""

    total: int
    count: int = 0
    size: FolderSize = field(default_factory=FolderSize)
    largest: list[FolderSize] = field(default_factory=list)


@dataclass
class _Failure:
    details: str


class Stopped(Exception):
    """The process was ended before it was done, on request or by the server when it stops."""


# ------------------------------------------------------------
# The process
# ------------------------------------------------------------


def run_apart(work: Callable[..., None], *args: Any, stop: Event | None = None) -> Iterator[Any]:
    """Run `work(send, *args)` in a new process, and yield what it sends until it ends.

    Setting *stop* ends the process, and raises `Stopped` here.

    *work* must be a function of a module that is quick to import, such as this one.
    """
    # Here, as every command loads this module and few need it
    import multiprocessing

    # Never a fork, which can hang when other threads hold locks
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_run, args=(sender, work, args), daemon=True)
    try:
        process.start()
        # The other end is then open in the new process only, so its end is noticed here
        sender.close()
        while True:
            if stop and stop.is_set():
                raise Stopped("on request")
            try:
                if not receiver.poll(_STOP_INTERVAL):
                    continue
                message = receiver.recv()
            except (EOFError, BrokenPipeError):  # the second is from `poll` on Windows
                break
            if isinstance(message, _Failure):
                raise RuntimeError(f"{work.__name__} failed\n{message.details}")
            yield message
        process.join()
        if process.exitcode:
            raise Stopped(f"{work.__name__} ended with code {process.exitcode}")
    finally:
        sender.close()
        receiver.close()
        if process.pid is not None:
            # Killed, as one that waits for a slow disk may not end when it is only asked to.
            process.kill()
            process.join(5)


def _run(sender: Connection, work: Callable[..., None], args: tuple[Any, ...]) -> None:
    # Ctrl+C reaches this process as well. The server ends it when it stops
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        work(sender.send, *args)
    except BrokenPipeError:  # nobody listens any more
        return
    except Exception:
        with suppress(OSError):
            sender.send(_Failure(traceback.format_exc()))


# ------------------------------------------------------------
# What runs there
# ------------------------------------------------------------


def remove_folders(_: Send, folders: list[str]) -> None:
    """Delete *folders* with everything in them, as far as possible."""
    for folder in folders:
        shutil.rmtree(folder, ignore_errors=True)


def measure_folders(send: Send, root: str, keep: int) -> None:
    """Add up the novel folders in *root*. Sends a `Measured` now and then, the last with all.

    *keep* is how many of the largest folders to tell about.
    """
    folders: list[os.DirEntry[str]] = []
    if os.path.isdir(root):
        with os.scandir(root) as entries:
            folders = [entry for entry in entries if entry.is_dir(follow_symlinks=False)]

    measured = Measured(total=len(folders))
    unsent: list[FolderSize] = []

    def report() -> None:
        # Of the largest so far and the new ones, so that no report goes through all again
        largest = [*measured.largest, *unsent]
        measured.largest = heapq.nlargest(keep, largest, key=lambda item: item.total)
        unsent.clear()
        send(measured)

    report()
    sent_at = time.monotonic()
    for folder in folders:
        item = _novel_size(folder)
        unsent.append(item)
        measured.count += 1
        for kind in (*_KINDS, "other", "total"):
            setattr(measured.size, kind, getattr(measured.size, kind) + getattr(item, kind))
        if time.monotonic() - sent_at >= _REPORT_INTERVAL:
            report()
            sent_at = time.monotonic()
    report()


def _novel_size(folder: os.DirEntry[str]) -> FolderSize:
    item = FolderSize(id=folder.name)
    seen: set[tuple[int, int]] = set()
    # What cannot be read is left out
    with suppress(OSError), os.scandir(folder.path) as entries:
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                item.other += _file_size(entry, seen)
            elif entry.name in _KINDS:
                size = _tree_size(entry.path, seen, links=entry.name == "images")
                setattr(item, entry.name, size)
            else:
                item.other += _tree_size(entry.path, seen)
    item.total = item.chapters + item.images + item.artifacts + item.other
    return item


def _tree_size(folder: str, seen: set[tuple[int, int]], links: bool = False) -> int:
    """Bytes of the files under *folder*. A file with several names counts once per *seen*.

    *links* tells that the folder may hold such files.
    """
    total = 0
    stack = [folder]
    while stack:
        with suppress(OSError), os.scandir(stack.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
                else:
                    total += _file_size(entry, seen, links)
    return total


def _file_size(entry: os.DirEntry[str], seen: set[tuple[int, int]], links: bool = False) -> int:
    try:
        # Chapters that show the same picture share one file (`ChapterImageService.reuse`).
        # On Windows a folder listing does not tell, so each file is asked.
        if links and os.name == "nt":
            stat = os.stat(entry.path, follow_symlinks=False)
        else:
            stat = entry.stat(follow_symlinks=False)
    except OSError:  # gone since the folder was listed, as a crawl renames what it has saved
        return 0
    if stat.st_nlink > 1 and stat.st_ino:
        key = (stat.st_dev, stat.st_ino)
        if key in seen:
            return 0
        seen.add(key)
    return stat.st_size
