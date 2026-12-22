"""novelcity.ir — Persian fan translations of web novels (WordPress + Elementor)."""

import html
import logging
import re
from typing import Any, Dict, Iterable, List
from urllib.parse import urlencode

from lncrawl.core import Chapter, CrawlerTemplate, Novel, PageSoup, SearchResult

logger = logging.getLogger(__name__)

_EXCLUDED_SLUGS = {"books", "uncategorized"}
_SLUG_RE = re.compile(r"/books/([^/?#]+)")
_CHAPTER_PREFIX_RE = re.compile(r"^.+?\s+–\s+(?=فصل)")
_SITE_TEXT_RE = re.compile(r"سایت ناول سیتی|©")


class NovelCityCrawler(CrawlerTemplate):
    base_url = "https://www.novelcity.ir/"
    language = "fa"
    can_search = True

    def _origin(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _novel_categories(self, items: Any) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for cat in items or []:
            if not isinstance(cat, dict):
                continue
            slug = cat.get("slug") or ""
            if not slug or slug in _EXCLUDED_SLUGS:
                continue
            if int(cat.get("count") or 0) <= 0:
                continue
            out.append(cat)
        return out

    def _novel_result(self, cat: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=html.unescape(cat.get("name") or "").strip(),
            url=f"{self._origin()}books/{cat['slug']}/",
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        items = self.scraper.get_json(
            f"{self._origin()}wp-json/wp/v2/categories?"
            + urlencode({"search": query, "per_page": 100})
        )
        return [self._novel_result(c) for c in self._novel_categories(items)]

    @staticmethod
    def _labelled(soup: PageSoup, selector: str, prefix: str) -> str:
        for node in soup.select(selector):
            text = node.get_text(" ", strip=True)
            if text.startswith(prefix):
                return text.partition(":")[2].strip()
        return ""

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        match = _SLUG_RE.search(self.absolute_url(novel.url))
        if not match:
            raise ValueError(f"Cannot determine novel slug from {novel.url!r}")
        slug = match.group(1)

        soup = self.scraper.get_soup(f"{self._origin()}books/{slug}/")

        title = self._labelled(soup, "h1.elementor-heading-title", "نام کتاب")
        if title:
            novel.title = title
        else:
            heading = soup.select_one("h1")
            novel.title = heading.get_text(" ", strip=True) if heading else ""

        novel.author = self._labelled(soup, "h2.elementor-heading-title", "نویسنده")
        translator = self._labelled(soup, "h2.elementor-heading-title", "مترجم")
        if translator:
            novel.translators = [translator]

        status_text = self._labelled(soup, "h2.elementor-heading-title", "وضعیت")
        novel.status = "Completed" if "تکمیل" in status_text else "Ongoing"

        cover = soup.select_one('meta[property="og:image"]')
        if cover and cover.get("content"):
            novel.cover_url = self.absolute_url(cover.get("content"))

        blurb = next(
            (
                block
                for block in soup.select(".elementor-widget-text-editor")
                if not _SITE_TEXT_RE.search(block.get_text(" ", strip=True))
            ),
            None,
        )
        if blurb is not None:
            lines = [self.cleaner.clean_text(line) for line in blurb.get_text("\n").split("\n")]
            novel.synopsis = "".join(f"<p>{line}</p>" for line in lines if line)
        else:
            desc = soup.select_one('meta[property="og:description"]')
            if desc and desc.get("content"):
                novel.synopsis = str(desc.get("content") or "").strip()

        self._read_chapters(slug, novel)

    def _read_chapters(self, slug: str, novel: Novel) -> None:
        cats = self.scraper.get_json(
            f"{self._origin()}wp-json/wp/v2/categories?" + urlencode({"slug": slug})
        )
        if not cats or not isinstance(cats, list):
            logger.warning("No category found for novel slug %s", slug)
            return
        cat_id = cats[0].get("id")

        page = 1
        while True:
            response = self.scraper.get(
                f"{self._origin()}wp-json/wp/v2/posts?"
                + urlencode(
                    {
                        "categories": cat_id,
                        "per_page": 100,
                        "page": page,
                        "orderby": "date",
                        "order": "asc",
                        "_fields": "id,link,title,date",
                    }
                )
            )
            items = response.json()
            for post in items or []:
                title = (post.get("title") or {}).get("rendered") or ""
                title = _CHAPTER_PREFIX_RE.sub("", html.unescape(title).strip())
                novel.add_chapter(url=post["link"], title=title)
            total_pages = int(response.headers.get("X-WP-TotalPages") or 1)
            if not items or page >= total_pages:
                break
            page += 1
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        widget = soup.select_one(".elementor-widget-theme-post-content")
        if not widget:
            chapter.body = ""
            return
        paragraphs = [
            f"<p>{p.inner_html}</p>" for p in widget.select("p") if p.get_text(strip=True)
        ]
        chapter.body = "\n".join(paragraphs)
