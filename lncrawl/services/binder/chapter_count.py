"""Tells how many chapters of a book have been added."""

from collections.abc import Iterable

from ...dao import Volume
from ...utils.live_progress import Report

# What the chapters stand for. The rest is for the pictures and for writing the file.
_CHAPTERS_PERCENT = 90


class ChapterCount:
    def __init__(self, report: Report, volumes: Iterable[Volume]) -> None:
        self._report = report
        self._total = sum(volume.chapter_count for volume in volumes)
        self._done = 0

    def add(self) -> None:
        self._done += 1
        total = max(self._total, self._done)
        self._report(
            _CHAPTERS_PERCENT * self._done // total,
            f"Added {self._done} of {total} chapters",
        )

    def finish(self) -> None:
        self._report(_CHAPTERS_PERCENT, "Adding the pictures and writing the file")
