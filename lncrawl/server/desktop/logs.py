"""What the app logs while it starts, kept for the loading page of the window."""

import logging
import time
from typing import Any

_LEVELS = ((logging.ERROR, "error"), (logging.WARNING, "warning"))


class StartupLog(logging.Handler):
    """Collects the log records of a start, until `drain` hands them over.

    It listens to this package's loggers, and to INFO also when the console shows less: the
    page has room for it, and a windowed app has no console at all. Nothing more is printed
    by that, as the console has its own level.

    It is not put on the root logger, since `ctx.logger.setup` clears that one when the server
    thread gets to it. uvicorn clears its loggers too, when its config is made, so the server
    adds this handler to them afterwards (`LocalServer`).
    """

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.setFormatter(logging.Formatter("%(message)s"))
        self._records: list[dict[str, Any]] = []
        self._logger = logging.getLogger("lncrawl")
        self._old_level = self._logger.level
        if self._logger.getEffectiveLevel() > logging.INFO:
            self._logger.setLevel(logging.INFO)
        self._logger.addHandler(self)
        self._others: list[logging.Logger] = []
        # The window's own notes, such as which browser it opened, say nothing to its reader.
        self.addFilter(lambda record: record.name != f"{__package__}.window")

    def listen_to(self, name: str) -> None:
        """Also collect what the logger *name* gets."""
        logger = logging.getLogger(name)
        if self not in logger.handlers:
            logger.addHandler(self)
            self._others.append(logger)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = next((name for no, name in _LEVELS if record.levelno >= no), "info")
            self._records.append(
                {
                    "time": time.strftime("%H:%M:%S", time.localtime(record.created)),
                    "level": level,
                    "text": self.format(record),  # with the traceback, if it has one
                }
            )
        except Exception:
            self.handleError(record)

    def drain(self) -> list[dict[str, Any]]:
        """The records since the last call."""
        self.acquire()
        try:
            records, self._records = self._records, []
            return records
        finally:
            self.release()

    def close(self) -> None:
        self._logger.removeHandler(self)
        self._logger.setLevel(self._old_level)
        for logger in self._others:
            logger.removeHandler(self)
        self._others.clear()
        super().close()
