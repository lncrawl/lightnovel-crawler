import hashlib
import logging
from pathlib import Path
import shutil
from threading import Event
from typing import Any

import requests
from scraper import extract_base

from ..assets.images import favicon_icon
from ..context import ctx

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
        favicon_url = f"{extract_base(url)}favicon.ico"

        filename = hashlib.md5(favicon_url.encode()).hexdigest()
        out_file = ctx.files.resolve(f"images/{filename}.ico")
        if out_file.is_file():
            return out_file

        try:
            self.download(favicon_url, out_file, signal)
        except Exception:
            logger.info(f"Failed to download favicon: {url}")
            out_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(favicon_icon(), out_file)

        return out_file
