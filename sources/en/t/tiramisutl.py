"""Tiramisutl (tiramisutl.com) — English translations of Chinese BL novels.

Stock Fictioneer site: stories at ``/story/<slug>/``, listing at ``/stories/``,
one chapter group per story. The apex host answers a WordPress.com hashcash
challenge (``Checking your browser...``) to the scraper, while the ``www.`` host
serves the pages normally; every request therefore goes to the ``www.`` host
(the URLs the site links to are rewritten on the way out only, never in results).
"""

from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.templates.fictioneer import FictioneerTemplate

_APEX_HOST = "tiramisutl.com"
_WWW_HOST = "www.tiramisutl.com"


def _via_www_one(url: str) -> str:
    parts = urlsplit(url)
    if (parts.hostname or "").lower() != _APEX_HOST:
        return url
    netloc = _WWW_HOST
    try:
        port = parts.port
    except ValueError:
        port = None
    if port:
        netloc = f"{netloc}:{port}"
    return urlunsplit(parts._replace(netloc=netloc))


class TiramisutlCrawler(FictioneerTemplate):
    base_url = ["https://www.tiramisutl.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".wordads-tag"])

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        url = self.build_novel_url(novel)
        return self.scraper.get_soup(_via_www_one(url))

    def build_chapter_url(self, chapter: Chapter) -> str:
        return _via_www_one(self.absolute_url(chapter.url))

    def download_image(self, url: str, output_file: Path) -> None:
        super().download_image(_via_www_one(url), output_file)
