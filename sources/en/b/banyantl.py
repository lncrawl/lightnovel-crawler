"""BanyanTL (banyantl.com) - WordPress, jormuntl theme, CPTs ``webnovel`` and ``chapter``.

- Catalog: ``/wp-json/wp/v2/webnovel``. Search uses the template's REST search.
- Novel page ``/novels/<slug>/``: title, Chinese title (alternative), author,
  status badge, genre and tag links, synopsis, and the og:image cover.
- Chapter list: ``admin-ajax.php`` action ``jormuntl_toc_page``.
- Body: the ``.chapter-content`` block of each chapter page.
"""

import logging
import re
from typing import List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.exceptions import LNException
from lncrawl.templates.wp_webnovel import WPWebnovelTemplate

logger = logging.getLogger(__name__)

_PLACEHOLDER_RE = re.compile(r"placeholder|default|no-?image", re.IGNORECASE)
_STATUS_RE = re.compile(r"status-(ongoing|completed|hiatus)", re.IGNORECASE)


class BanyanTLCrawler(WPWebnovelTemplate):
    base_url = ["https://banyantl.com/"]
    language = "en"
    credit_site = "banyantl"
    extra_bad_css = frozenset(
        {
            ".jt-in-content-ad",
            ".watermark-hidden",
            "[data-watermark]",
            "[style*='display:none']",
            "[style*='font-size:0']",
            ".chapter-bottom-nav",
        }
    )

    def read_novel(self, novel: Novel) -> None:
        slug = novel.url.rstrip("/").split("/")[-1]
        recs = self.scraper.get_json(f"{self.api}webnovel?slug={quote_plus(slug)}&_fields=id,slug")
        if not isinstance(recs, list) or not recs:
            raise LNException(f"No webnovel record for {novel.url}")
        novel_id = recs[0]["id"]

        soup = self.scraper.get_soup(novel.url)
        self._parse_novel_page(soup, novel)
        if soup.select_one('#novel-toc[data-by-volume="true"]'):
            logger.warning(f"Volume-grouped TOC is not handled for {novel.url}")

        self._load_toc(novel, novel_id)

    def _parse_novel_page(self, soup: PageSoup, novel: Novel) -> None:
        h1 = soup.select_one("h1")
        if h1:
            novel.title = h1.text
            raw = h1.tag.find_next_sibling("p") if h1.tag else None
            zh = PageSoup(raw)
            zh_text = zh.text if zh else ""
            if zh_text and zh_text != novel.title:
                novel.alternative_titles = [zh_text]

        book = self._book_ld(soup)
        author = book.get("author")
        if isinstance(author, dict):
            author = [author]
        if isinstance(author, list):
            names = [a.get("name", "").strip() for a in author if isinstance(a, dict)]
            novel.author = ", ".join(n for n in names if n)

        meta = soup.select_one('meta[property="og:image"]')
        cover = str(meta.get("content", "") or "").strip() if meta else ""
        if cover and not _PLACEHOLDER_RE.search(cover):
            novel.cover_url = self.absolute_url(cover)

        syn = soup.select_one(".jt-hero-synopsis")
        if syn:
            paras = [p.text for p in syn.select("p")]
            novel.synopsis = "\n".join(x for x in paras if x)

        novel.tags = list(
            dict.fromkeys(self._field_links(soup, "Genres") + self._field_links(soup, "Tags"))
        )

        badge = soup.select_one(".status-badge")
        m = _STATUS_RE.search(str(badge.get("class") or "")) if badge else None
        novel.status = m.group(1).capitalize() if m else "Unknown"

    @staticmethod
    def _field_links(soup: PageSoup, label: str) -> List[str]:
        for span in soup.select("span.jt-field-label"):
            if span.text.lower() == label.lower() and span.parent:
                links = [a.text for a in span.parent.select("a")]
                return [x for x in links if x]
        return []

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        root = soup.select_one(".chapter-content")
        if not root:
            raise LNException(f"No chapter body at {chapter.url}")
        self._strip_credits(root)
        chapter.body = self.cleaner.extract_contents(root)
