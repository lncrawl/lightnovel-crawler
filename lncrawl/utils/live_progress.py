"""How far a running job is inside its one item, such as the pages of an e-book being made.

Kept in memory and not in the database: it changes many times a second, is worth nothing once the
job has ended, and only the process that runs the job knows it.
"""

from collections.abc import Callable, Iterable
from threading import Lock
from typing import NamedTuple

# Told by whatever does the work: how far it is in percent, and what it is doing.
Report = Callable[[int, str], None]


class Progress(NamedTuple):
    percent: int
    message: str


_running: dict[str, Progress] = {}
_lock = Lock()


def no_report(percent: int, message: str) -> None:
    """For work that nobody watches."""


def find_progress(job_id: str) -> Progress | None:
    return _running.get(job_id)


class LiveProgress:
    """A `Report` that shows on a job and on every job above it, until it is closed.

    What is reported after that is dropped, because a thread that watches the work can be late.
    """

    def __init__(self, job_ids: Iterable[str], label: str = "") -> None:
        self._job_ids = list(job_ids)
        self._label = label
        self._closed = False

    def __call__(self, percent: int, message: str) -> None:
        # Never 100, which is for the job itself to say.
        progress = Progress(min(99, max(0, percent)), f"{self._label}{message}")
        with _lock:
            if not self._closed:
                _running.update(dict.fromkeys(self._job_ids, progress))

    def close(self) -> None:
        with _lock:
            self._closed = True
            for job_id in self._job_ids:
                _running.pop(job_id, None)
