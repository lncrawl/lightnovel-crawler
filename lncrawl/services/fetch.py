import hashlib
from io import BytesIO
import logging
from pathlib import Path
import threading
from threading import Event
import time
from typing import Any

from PIL import Image
import requests
from scraper import extract_base

from ..assets.images import favicon_icon
from ..context import ctx
from ..utils.public_http import fetch_public

logger = logging.getLogger(__name__)


class FetchService:
    """Shared HTTP client for non-crawl traffic (translator service, Calibre
    API, favicons, published sources).

    One scraper for the process, from `ctx.scraper.plain()`. A job's abort signal is
    passed per request rather than assigned to the session, so nothing a caller sets
    can reach another thread's request.
    """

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
    ) -> bytes:
        resp = ctx.scraper.plain().get(url, signal=signal)
        resp.raise_for_status()
        return resp.content

    def download(
        self,
        url: str,
        file: Path,
        signal: Event | None = None,
    ) -> None:
        ctx.scraper.plain().get_file(url, output_file=file, signal=signal)
        logger.debug(f"Downloaded: {file}")

    def favicon(
        self,
        url: str,
        signal: Event | None = None,
    ) -> Path:
        """The icon of the site at *url*, or the default one.

        Anyone can ask for any address here, without a login, so the request only goes to the
        public internet, and only a small picture is kept. Files are in a folder of their own,
        because the one used before could hold whatever a server had answered.
        """
        favicon_url = f"{extract_base(url)}favicon.ico"

        filename = hashlib.sha256(favicon_url.encode()).hexdigest()[:32]
        out_file = ctx.files.resolve(f"favicons/{filename}.ico")
        if out_file.is_file():
            return out_file

        with _failed_lock:
            failed_at = _failed.get(filename)
        if failed_at is not None and time.monotonic() - failed_at < _RETRY_AFTER:
            return favicon_icon()

        try:
            content = fetch_public(favicon_url, max_bytes=_MAX_FAVICON_BYTES)
            _require_picture(content)
            out_file.parent.mkdir(parents=True, exist_ok=True)
            tmp_file = out_file.with_suffix(f".tmp{threading.get_ident()}")
            tmp_file.write_bytes(content)
            tmp_file.replace(out_file)
        except Exception:
            logger.info(f"Failed to download favicon: {url}")
            # Remembered here, not on disk: a file for every address asked for would fill it.
            with _failed_lock:
                if len(_failed) >= _MAX_FAILED:
                    _failed.pop(next(iter(_failed)))
                _failed[filename] = time.monotonic()
            return favicon_icon()

        return out_file


_MAX_FAVICON_BYTES = 512 * 1024
_PICTURE_FORMATS = {"ICO", "PNG", "JPEG", "GIF", "WEBP", "BMP"}
_RETRY_AFTER = 6 * 3600.0
_MAX_FAILED = 4096
_failed: dict[str, float] = {}
_failed_lock = threading.Lock()


def _require_picture(content: bytes) -> None:
    """Raise unless *content* is a picture in a format a browser shows as one."""
    with Image.open(BytesIO(content), formats=sorted(_PICTURE_FORMATS)) as image:
        image.verify()
