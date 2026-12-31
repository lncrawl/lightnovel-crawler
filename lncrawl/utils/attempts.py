from collections import deque
from threading import Lock
import time

# Keys that ran out are only looked for once this many are held
_SWEEP_ABOVE = 1000


class Attempts:
    """At most *limit* tries under one key within *seconds*.

    Kept in memory: a restart forgets them, and each server process counts by itself.
    That is enough to make guessing hopeless, and nothing breaks when a count is lost.
    """

    def __init__(self, limit: int, seconds: float) -> None:
        self._limit = limit
        self._seconds = seconds
        self._lock = Lock()
        self._times: dict[str, deque[float]] = {}

    def take(self, key: str) -> bool:
        """Count one more try under *key*. False when it is one too many, and then not counted."""
        now = time.monotonic()
        oldest = now - self._seconds
        with self._lock:
            if len(self._times) > _SWEEP_ABOVE:
                self._sweep(oldest)
            times = self._times.setdefault(key, deque())
            while times and times[0] <= oldest:
                times.popleft()
            if len(times) >= self._limit:
                return False
            times.append(now)
            return True

    def is_spent(self, key: str) -> bool:
        """Whether one more try under *key* would be one too many. Counts nothing."""
        oldest = time.monotonic() - self._seconds
        with self._lock:
            return sum(at > oldest for at in self._times.get(key, ())) >= self._limit

    def _sweep(self, oldest: float) -> None:
        for key in [k for k, times in self._times.items() if not times or times[-1] <= oldest]:
            del self._times[key]
