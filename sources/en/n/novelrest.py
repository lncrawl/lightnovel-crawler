"""novelrest.com (formerly bunnynovel.com) - English translations of Chinese web novels.

WordPress site. Each novel is a WordPress category and its chapters are the
posts inside that category. Listing, search and the chapter list use the
public ``/wp-json/wp/v2`` API. Novel metadata (status, author, genres, tags,
synopsis, cover) is read from the series page ``/series/<slug>/``, and chapter
bodies from the post's ``.entry-content``.
"""

import html
import logging
import re
from typing import Any, Dict, Iterable, List
from urllib.parse import quote_plus

from lncrawl.core import Novel, NovelStatus, PageSoup, SearchResult, parse_status
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

# Image CDN proxy (i0-i3.wp.com) wraps the WordPress uploads; the original is
# served from the site itself, without the resize query.
_CDN_RE = re.compile(r"^https?://i\d\.wp\.com/")


def _info_value(soup: PageSoup, label: str) -> str:
    """Value of a ``<span><b>Label:</b> value</span>`` pair in the series info block."""
    for span in soup.select(".spe span"):
        b = span.find("b")
        if not b:
            continue
        if b.get_text(strip=True).rstrip(":").lower() != label.lower():
            continue
        text = span.get_text(" ", strip=True)
        return text.split(":", 1)[1].strip() if ":" in text else ""
    return ""


class NovelrestCrawler(WpCategoryTemplate):
    base_url = ["https://novelrest.com/"]
    language = "en"

    can_search = True
    novel_url_pattern = r"/series/([^/?#]+)"
    chapter_body_selector = ".entry-content"
    landing_link_selector = ""

    def _novel_url(self, slug: str) -> str:
        return f"{self.scraper.origin}series/{slug}/"

    def _fetch_categories(self, query: str) -> List[Dict[str, Any]]:
        cats: List[Dict[str, Any]] = []
        page = 1
        while True:
            resp = self.scraper.get(
                f"{self.scraper.origin}wp-json/wp/v2/categories?{query}"
                f"&per_page=100&page={page}&_fields=id,name,slug,count"
            )
            batch = resp.json()
            cats.extend(batch)
            total_pages = int(resp.headers.get("X-WP-TotalPages") or 1)
            if not batch or page >= total_pages:
                break
            page += 1
        return cats

    def search(self, query: str) -> Iterable[SearchResult]:
        cats = self._fetch_categories(f"search={quote_plus(query)}")
        return [
            SearchResult(
                title=html.unescape(str(c["name"])).strip(),
                url=self._novel_url(str(c["slug"])),
                info=f"{c.get('count', 0)} chapters",
            )
            for c in cats
            if c.get("count", 0) > 0
        ]

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author = _info_value(soup, "Author")
        if author:
            novel.author = author

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status = _info_value(soup, "Status")
        novel.status = parse_status(status) or NovelStatus.unknown.value

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        tags: List[str] = []
        for a in soup.select(".genxed a, .bottom.tags a"):
            tag = a.get_text(" ", strip=True)
            if tag and tag not in tags:
                tags.append(tag)
        novel_type = _info_value(soup, "Type")
        if novel_type and novel_type not in tags:
            tags.append(novel_type)
        novel.tags = tags

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        img = soup.select_one(".thumb img, .thumbook img, .ts-post-image")
        if img and img.get("src"):
            cover = _CDN_RE.sub("https://", str(img.get("src")))
            novel.cover_url = self.absolute_url(cover.split("?", 1)[0])

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        synopsis = soup.select_one(".synp .entry-content")
        if not synopsis:
            return
        paragraphs = [
            p.get_text(" ", strip=True)
            for p in synopsis.find_all("p")
            if p.get_text(strip=True) and p.get_text(strip=True) != novel.title
        ]
        novel.synopsis = "\n".join(paragraphs)

    def chapter_title(self, title: str, prefix: str) -> str:
        return title
