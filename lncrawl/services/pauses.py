from dataclasses import dataclass
import logging
import math
from threading import Lock
import time

logger = logging.getLogger(__name__)

# How long a source is left alone, in seconds, each time in a row that its site says it was asked
# too much. Never the wait that the site asks for, which can be any number: one asked for 40 hours
# with a page that only wanted to see a browser.
_PAUSES = (5 * 60, 10 * 60, 20 * 60, 40 * 60, 60 * 60)


@dataclass
class _Pause:
    count: int
    until: float


class SourcePauses:
    """The sources that are left alone for now, because their sites said they were asked too much.

    Kept in memory only. After a restart the first request finds out again.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._pauses: dict[str, _Pause] = {}

    def start(self, domain: str) -> None:
        """Leave *domain* alone, for longer each time in a row."""
        now = time.monotonic()
        with self._lock:
            pause = self._pauses.get(domain)
            if pause and pause.until > now:
                return  # jobs that ran side by side found the same limit
            count = pause.count + 1 if pause else 1
            seconds = _PAUSES[min(count, len(_PAUSES)) - 1]
            self._pauses[domain] = _Pause(count, now + seconds)
        logger.warning(f"{domain} was asked too much. Paused for {seconds // 60} minutes")

    def worked(self, domain: str) -> None:
        """Forget the pauses of *domain*, unless one still runs: a job from before it proves nothing."""
        now = time.monotonic()
        with self._lock:
            pause = self._pauses.get(domain)
            if pause and pause.until <= now:
                del self._pauses[domain]

    def left(self, domain: str | None) -> float:
        """How many seconds *domain* is still left alone, or 0."""
        with self._lock:
            pause = self._pauses.get(domain or "")
            return max(0.0, pause.until - time.monotonic()) if pause else 0.0

    def minutes_left(self, domain: str) -> int:
        return math.ceil(self.left(domain) / 60)

    def reason(self, domain: str) -> str:
        """What a job of *domain* fails with that does not wait for the end of the pause."""
        minutes = max(1, self.minutes_left(domain))
        return f"{domain} gives no more pages for now. Try again in {minutes} min."

    def worth_waiting(self) -> set[str]:
        """The paused sources whose jobs stay in the queue.

        One that said no after every pause is not among them. Its jobs would stay open for good,
        so they fail with the reason, and without another request to the site.
        """
        now = time.monotonic()
        with self._lock:
            return {
                domain
                for domain, pause in self._pauses.items()
                if pause.until > now and pause.count <= len(_PAUSES)
            }
