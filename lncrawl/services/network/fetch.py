from collections.abc import Iterator
from contextlib import contextmanager
import hashlib
import logging
from pathlib import Path
from threading import Event, Lock
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin

import requests
from scraper import extract_base, extract_host

from ...assets.images import favicon_icon
from ...context import ctx
from ...exceptions import AbortedException, ServerError
from ...utils.file_tools import atomic_write

if TYPE_CHECKING:
    from PIL.Image import Image
    from scraper import Scraper

logger = logging.getLogger(__name__)

# A page waits for the icon, so all of its requests together end after this many seconds.
_ICON_TIME_LIMIT = 15.0
_ICON_SIZE = 128
_MAX_ICON_PIXELS = 4_000_000
_MAX_ICON_LINKS = 3

# Pillow opens other formats too, and starts another program for some of them.
_ICON_FORMATS = {"ICO", "PNG", "JPEG", "GIF", "WEBP", "BMP"}
_RETRY_AFTER = 3600.0
_MAX_FAILED = 4096


class FetchService:
    """Shared HTTP client for non-crawl traffic (translator service, published sources), and
    the icons of sites.

    One scraper for the process, from `ctx.scraper.plain()`. A job's abort signal is
    passed per request rather than assigned to the session, so nothing a caller sets
    can reach another thread's request.

    Icons are asked for as the pictures of a chapter are, with what the crawls know about the
    site, because many sites refuse a plain request.
    """

    def __init__(self) -> None:
        self._icon_lock = Lock()
        self._icon_busy: dict[str, Lock] = {}
        self._icon_failed: dict[str, float] = {}

    def post(
        self,
        url: str,
        signal: Event | None = None,
        **kwargs: Any,
    ) -> requests.Response:
        return ctx.scraper.plain().post(url, signal=signal, **kwargs)

    def get(
        self,
        url: str,
        signal: Event | None = None,
        time_limit: float | None = None,
    ) -> bytes:
        """What is at *url*. All attempts together end after *time_limit* seconds."""
        if time_limit is None:
            resp = ctx.scraper.plain().get(url, signal=signal)
        else:
            deadline = _Deadline(time_limit, signal)
            try:
                resp = ctx.scraper.plain().get(url, signal=deadline, timeout=time_limit)
            except AbortedException as e:
                if signal is not None and signal.is_set():
                    raise
                raise requests.Timeout(f"no answer from {extract_host(url)}") from e
        resp.raise_for_status()
        return resp.content

    def favicon(self, url: str) -> Path:
        """The icon of the site at *url*, or the default one."""
        base = extract_base(url)
        filename = hashlib.sha256(f"{base}favicon.ico".encode()).hexdigest()[:32]
        file = ctx.files.resolve(f"favicons/{filename}.ico")
        if file.is_file():
            return file

        # A page shows many novels of one site, which is asked once for all of them.
        with self._icon_lock:
            busy = self._icon_busy.setdefault(filename, Lock())
        with busy:
            if file.is_file():
                return file
            failed_at = self._icon_failed.get(filename)
            if failed_at is not None and time.monotonic() - failed_at < _RETRY_AFTER:
                return favicon_icon()

            try:
                icon = _find_icon(base)
                with atomic_write(file) as tmp:
                    icon.save(tmp, "ICO", sizes=[icon.size])
                return file
            except Exception as e:
                logger.info(f"No icon of {base}: {e}")
                # Kept here, not on disk: a file for every address asked for would fill it.
                with self._icon_lock:
                    if len(self._icon_failed) >= _MAX_FAILED:
                        self._icon_failed.pop(next(iter(self._icon_failed)))
                    self._icon_failed[filename] = time.monotonic()
                return favicon_icon()
            finally:
                with self._icon_lock:
                    self._icon_busy.pop(filename, None)


class _Deadline:
    """An abort signal that is set when the time is over, or when *other* is set."""

    def __init__(self, seconds: float, other: Event | None = None) -> None:
        self._end = time.monotonic() + seconds
        self._other = other

    def is_set(self) -> bool:
        return time.monotonic() > self._end or (self._other is not None and self._other.is_set())


def _find_icon(base: str) -> "Image":
    """The icon at the usual address, or else the first that the home page names and that opens."""
    deadline = _Deadline(_ICON_TIME_LIMIT)
    with ctx.scraper.probe(base, timeout=_ICON_TIME_LIMIT / 2, untrusted=True) as scraper:
        for address in _icon_addresses(scraper, base, deadline):
            if deadline.is_set():
                break
            try:
                with _no_trace(address):
                    return _small(scraper.get_image(address, signal=deadline))
            except Exception as e:
                logger.debug(f"No icon at {address}: {e!r}")
    raise LookupError("none of its addresses gave a picture")


def _icon_addresses(scraper: "Scraper", base: str, deadline: _Deadline) -> Iterator[str]:
    yield f"{base}favicon.ico"
    try:
        with _no_trace(base):
            page = scraper.get_soup(base, signal=deadline)
    except Exception as e:
        logger.debug(f"No home page at {base}: {e!r}")
        return
    links = page.select('link[rel~="icon" i][href], link[rel~="apple-touch-icon" i][href]')
    found = [urljoin(scraper.last_url or base, str(link["href"]).strip()) for link in links]
    # Pillow cannot read an SVG
    yield from [url for url in found if ".svg" not in url and "image/svg" not in url][
        :_MAX_ICON_LINKS
    ]


@contextmanager
def _no_trace(url: str) -> Iterator[None]:
    """Let the scraper forget a site that has no source and that it did not know before.

    Any user can ask for any address, and the memory holds a limited number of sites. The ones
    that are crawled would be dropped for them.
    """
    known = ctx.scraper.knows(url) is not None or _has_source(url)
    try:
        yield
    finally:
        if not known:
            ctx.scraper.memory.forget(url)


def _has_source(url: str) -> bool:
    try:
        return bool(ctx.sources.get_source(extract_host(url)))
    except ServerError:
        return False


def _small(image: "Image") -> "Image":
    if image.format not in _ICON_FORMATS:
        raise ValueError(f"{image.format} is not a format for an icon")
    if image.width * image.height > _MAX_ICON_PIXELS:
        raise ValueError(f"{image.width}x{image.height} is too large for an icon")
    icon = image.convert("RGBA")
    icon.thumbnail((_ICON_SIZE, _ICON_SIZE))
    return icon
