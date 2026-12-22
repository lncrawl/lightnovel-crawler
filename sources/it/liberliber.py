"""Liber Liber (liberliber.it) — public-domain Italian literature.

Each work lives at ``/autori/<letter>/<author>/<work>/`` and carries a
metadata block (titolo, autore, cura, ...). The work page links to a download
interstitial (``/opere/download/?op=<id>&type=opera_url_epub``) which points to
the real EPUB on ``liberliber.eu``. One work = one EPUB = one volume; every
spine document of the EPUB becomes a chapter via :class:`EpubCrawler`.
"""

import logging
import re
from typing import Dict, Iterable, List
from urllib.parse import quote

from lncrawl.core import Novel, PageSoup, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.epub import EpubCrawler

logger = logging.getLogger(__name__)

_WORK_RE = re.compile(r"^https://liberliber\.it/autori/[^/]+/[^/]+/[^/]+/$")
_EPUB_RE = re.compile(r"https?://[^\"'\s<>]+\.epub\b", re.IGNORECASE)
_PUBLISHER_RE = re.compile(r":\s*([^:,\[\]]+?)\s*,\s*\[?\d{4}")
_MATTER_IT_RE = re.compile(
    r"(copertina|frontespizio|colophon|liber\s*liber|indice|sommario|informazioni|pagina\s+del\s+titolo"
    r"|tavola\s+dei\s+contenuti|\btoc\b)",
    re.IGNORECASE,
)


class LiberLiberCrawler(EpubCrawler):
    base_url = "https://liberliber.it/"
    language = "it"
    can_search = True

    # -- helpers ------------------------------------------------------- #

    def _is_matter(self, path: str, title: str = "") -> bool:
        if super()._is_matter(path, title):
            return True
        return bool(_MATTER_IT_RE.search(f"{path} {title}"))

    @staticmethod
    def _fields(post: PageSoup) -> Dict[str, str]:
        """Read ``label: value`` pairs from the work metadata block."""
        strings = list(post.tag.stripped_strings) if post.tag else []
        fields: Dict[str, str] = {}
        for index, text in enumerate(strings[:-1]):
            if text.endswith(":") and len(text) < 40:
                key = text[:-1].strip().lower()
                if key and key not in fields:
                    fields[key] = strings[index + 1]
        return fields

    def _work_results(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select('a[href*="/autori/"]'):
            url = self.absolute_url(a.get("href") or "").rstrip("/") + "/"
            if not _WORK_RE.match(url) or url in seen:
                continue
            title = a.text
            if not title:
                continue
            seen.add(url)
            results.append(SearchResult(title=title, url=url))
        return results

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        home = self.scraper.origin.rstrip("/") + "/"
        soup = self.scraper.get_soup(f"{home}?s={quote(query)}")
        return self._work_results(soup)[:20]

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(self.absolute_url(novel.url))

        post = soup.select_one(".post-content")
        if not post:
            raise LNException("No metadata block on work page")
        fields = self._fields(post)

        novel.title = fields.get("titolo") or ""
        subtitle = fields.get("sottotitolo")
        if subtitle:
            novel.alternative_titles = [subtitle]

        novel.author = fields.get("autore") or ""
        novel.synopsis = fields.get("descrizione breve") or ""

        # Cover is left to the EPUB: og:image on the site is a generic logo.
        subject = fields.get("soggetto bisac")
        if subject:
            novel.genres = [subject]

        editor = fields.get("cura")
        if editor:
            novel.editors = [editor]

        reference = fields.get("opera di riferimento") or ""
        publisher = _PUBLISHER_RE.search(reference)
        if publisher:
            novel.original_publisher = publisher.group(1).strip()

        novel.status = "Completed"

        # Resolve the real EPUB: work page -> download interstitial -> .epub.
        download = post.select_one('a[href*="type=opera_url_epub"]')
        if not download or not download.get("href"):
            raise LNException("No EPUB download offered for this work")
        interstitial = self.scraper.get_soup(self.absolute_url(download["href"]))
        match = _EPUB_RE.search(str(interstitial))
        if not match:
            raise LNException("EPUB link not found on download page")
        self.epub_url = match.group(0)
        logger.info(f"EPUB for {novel.title}: {self.epub_url}")

        super().read_novel(novel)
