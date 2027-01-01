"""A file that only one process can hold at a time.

The system lets go of it when the process ends, also after a crash, so no lock is ever left over.
"""

import errno
from io import BufferedRandom
import logging
from pathlib import Path
import sys
import time

logger = logging.getLogger(__name__)

# What the system says when another process has the lock
_TAKEN = (errno.EACCES, errno.EAGAIN)


class FileLock:
    def __init__(self, file: Path) -> None:
        self._file = file
        self._held: BufferedRandom | None = None

    def take(self, wait: float = 0.0) -> bool:
        """Hold the file until `release`. False if another process still has it after *wait* seconds.

        Where files cannot be locked, such as on some network drives, it counts as held.
        """
        deadline = time.monotonic() + wait
        while not self._try():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)
        return True

    def release(self) -> None:
        if self._held is not None:
            self._held.close()
            self._held = None

    def _try(self) -> bool:
        if self._held is not None:
            return True
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            held = self._file.open("a+b")
        except OSError as e:
            logger.debug(f"No lock on {self._file}: {e}")
            return True
        try:
            _lock(held.fileno())
        except OSError as e:
            held.close()
            if e.errno in _TAKEN:
                return False
            logger.debug(f"No lock on {self._file}: {e}")
            return True
        self._held = held
        return True


def _lock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
