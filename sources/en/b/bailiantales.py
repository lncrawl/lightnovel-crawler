"""Bailiantales (bailiantales.com) - WordPress, jormuntl theme, CPTs ``webnovel`` and ``chapter``.

- Catalog and novel record: ``/wp-json/wp/v2/webnovel``. Title, synopsis, cover,
  status and genres come from the record.
- Chapter list: ``admin-ajax.php`` action ``jormuntl_toc_page``; rows with a lock
  class or a password-protected chapter record are skipped and counted.
- Body: ``/wp-json/wp/v2/chapter?slug=...`` (``content.rendered``).
"""

from html import unescape
import logging
import re
from typing import Any, Optional, Tuple
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.exceptions import LNException
from lncrawl.templates.wp_webnovel import WPWebnovelTemplate

logger = logging.getLogger(__name__)

_PLACEHOLDER_RE = re.compile(r"placeholder|default|no-?image", re.IGNORECASE)


class BailiantalesCrawler(WPWebnovelTemplate):
    base_url = ["https://bailiantales.com/"]
    language = "en"
    credit_site = "bailiantales"

    def read_novel(self, novel: Novel) -> None:
        slug = novel.url.rstrip("/").split("/")[-1]
        recs = self.scraper.get_json(
            f"{self.api}webnovel?slug={quote_plus(slug)}&_embed=wp:featuredmedia"
        )
        if not isinstance(recs, list) or not recs:
            raise LNException(f"No webnovel record for {novel.url}")
        rec = recs[0]
        novel_id = rec["id"]

        novel.title = self._title_of(rec)
        novel.tags = self._names_of("novel_genre", rec.get("novel_genre"))
        novel.status = self._status_of(rec.get("novel_status"))
        novel.synopsis = self._text_of(rec.get("content", {}).get("rendered", ""))
        author, alt_titles, cover = self._page_meta(novel)
        novel.author = author
        novel.alternative_titles = alt_titles
        novel.cover_url = cover or ""

        self._load_toc(novel, novel_id)
        if not novel.chapters:
            raise LNException("No free chapters are available for this novel")

    @staticmethod
    def _title_of(rec: dict) -> str:
        return unescape(rec.get("title", {}).get("rendered", "")).strip()

    def _page_meta(self, novel: Novel) -> Tuple[str, list, Optional[str]]:
        """Author and cover from the novel page, best effort.

        The featured media of the REST record is not public (401), so the cover
        is the og:image of the page. The page sits behind a challenge the
        scraper handles on its own; if it cannot be read, fields stay empty.
        """
        try:
            soup = self.scraper.get_soup(novel.url)
        except Exception as e:
            logger.debug(f"Novel page unavailable for {novel.url}: {e}")
            return "", [], None

        author = ""
        book = self._book_ld(soup)
        auth = book.get("author")
        if isinstance(auth, dict):
            auth = [auth]
        if isinstance(auth, list):
            names = [a.get("name", "").strip() for a in auth if isinstance(a, dict)]
            author = ", ".join(n for n in names if n)
        meta = soup.select_one('meta[property="og:image"]')
        cover: Optional[str] = (str(meta.get("content") or "").strip() if meta else "") or None
        if cover and _PLACEHOLDER_RE.search(cover):
            cover = None
        return author, [], cover

    # -- chapter list -------------------------------------------------- #

    def _row_chapter(self, row: PageSoup, href: str) -> Optional[Chapter]:
        chapter_id = row.get("data-chapter")
        if self._is_locked(row) or self._is_protected(chapter_id):
            return None
        chapter = super()._row_chapter(row, href)
        if chapter is None:
            return None
        chapter.chapter_id = chapter_id
        return chapter

    def _is_protected(self, chapter_id: Any) -> bool:
        """True when the chapter record is password-protected (no public body)."""
        if not chapter_id:
            return False
        rec = self.scraper.get_json(
            f"{self.api}chapter/{quote_plus(str(chapter_id))}?_fields=id,content"
        )
        return isinstance(rec, dict) and bool((rec.get("content") or {}).get("protected"))

    # -- body ---------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        chapter_id = chapter.get("chapter_id")
        if not chapter_id:
            raise LNException(f"No chapter id for {chapter.url}")
        rec = self.scraper.get_json(
            f"{self.api}chapter/{quote_plus(str(chapter_id))}?_fields=id,slug,content"
        )
        if not isinstance(rec, dict):
            raise LNException(f"No chapter record at {chapter.url}")
        html = (rec.get("content") or {}).get("rendered", "")
        if not html.strip():
            raise LNException(f"Empty chapter body at {chapter.url}")
        soup = self.scraper.make_soup(html)
        root = soup.body if soup.body else soup
        self._strip_credits(root)
        chapter.body = self.cleaner.extract_contents(root)
