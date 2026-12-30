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

Send = Callable[[Any], None]

_KINDS = ("chapters", "images", "artifacts")
_PROGRESS_INTERVAL = 0.5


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
class Progress:
    done: int
    total: int


@dataclass
class Measured:
    count: int = 0
    size: FolderSize = field(default_factory=FolderSize)
    largest: list[FolderSize] = field(default_factory=list)


@dataclass
class _Failure:
    details: str


class Stopped(Exception):
    """The process was ended from outside, such as by the server when it stops."""


# ------------------------------------------------------------
# The process
# ------------------------------------------------------------


def run_apart(work: Callable[..., None], *args: Any) -> Iterator[Any]:
    """Run `work(send, *args)` in a new process, and yield what it sends until it ends.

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
            try:
                message = receiver.recv()
            except EOFError:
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
            process.terminate()
            process.join()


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
    """Add up the novel folders in *root*. Sends `Progress` at times, and `Measured` at the end.

    *keep* is how many of the largest folders to tell about.
    """
    folders: list[os.DirEntry[str]] = []
    if os.path.isdir(root):
        with os.scandir(root) as entries:
            folders = [entry for entry in entries if entry.is_dir(follow_symlinks=False)]

    send(Progress(0, len(folders)))
    sent_at = time.monotonic()
    items: list[FolderSize] = []
    for folder in folders:
        items.append(_novel_size(folder))
        if time.monotonic() - sent_at >= _PROGRESS_INTERVAL:
            send(Progress(len(items), len(folders)))
            sent_at = time.monotonic()

    send(
        Measured(
            count=len(items),
            size=FolderSize(
                chapters=sum(item.chapters for item in items),
                images=sum(item.images for item in items),
                artifacts=sum(item.artifacts for item in items),
                other=sum(item.other for item in items),
                total=sum(item.total for item in items),
            ),
            largest=heapq.nlargest(keep, items, key=lambda item: item.total),
        )
    )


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
