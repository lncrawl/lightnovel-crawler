from typing import TYPE_CHECKING, Any

from PIL import UnidentifiedImageError
from requests.exceptions import RequestException

# `AbortedException` is lncrawl's own exported name and stays as it is: the scraper
# renamed the class to `Aborted` in 1.0, and chasing that through ~45 raise/except
# sites would churn every job handler for no behavioural change.
from scraper.browser import RenderError, SolveError
from scraper.exceptions import (
    Aborted as AbortedException,
    Blocked,
    MissingDependency,
    Poisoned,
    TierUnavailable,
)

if TYPE_CHECKING:
    # The errors of the services. Their module imports this one, so they are
    # resolved lazily via ``__getattr__`` and statically via this block.
    from ._server_errors import (
        ServerError,
        ServerErrors,
        WebSocketError,
        WebSocketErros,
        get_exception_handlers,
    )

__all__ = [
    "LNException",
    "OutdatedChapter",
    "ServerError",
    "ServerErrors",
    "WebSocketError",
    "WebSocketErros",
    "AbortedException",
    "ScraperErrorGroup",
    "get_exception_handlers",
]


class LNException(Exception):
    pass


class OutdatedChapter(LNException):
    """A stored chapter lacks a value that its source takes from the chapter list.

    A definition may fetch a chapter by something only its own list gives, such as the id of the
    chapter in an API. A chapter that was listed by the crawler it replaced does not have it.
    """


ScraperErrorGroup = (
    Blocked,
    Poisoned,
    RenderError,
    SolveError,
    TierUnavailable,
    MissingDependency,
    RequestException,
    UnidentifiedImageError,
)

# Names served lazily from `_server_errors`, which imports this module.
_SERVER_NAMES = frozenset(
    {
        "ServerError",
        "ServerErrors",
        "WebSocketError",
        "WebSocketErros",
        "get_exception_handlers",
    }
)


def __getattr__(name: str) -> Any:
    if name in _SERVER_NAMES:
        from . import _server_errors

        return getattr(_server_errors, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
