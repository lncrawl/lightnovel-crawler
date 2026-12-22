"""Novelonomicon (novelonomicon.com) - English translations of web novels.

WordPress site. Each novel is a WordPress category and its chapters are the
posts inside it. The public ``/wp-json/wp/v2`` API gives the chapter list and
each chapter's ``content.rendered`` body. Novel metadata (author, status,
cover, synopsis, tags) comes from the novel page.

Patreon early access: the newest chapters of a novel are held back for
patrons. Their HTML page shows an ``aguq-paywall`` block and they are not in
the public API. They are not listed, and any locked body that still comes
back is skipped. Idle-talk posts, illustration galleries and other non-chapter
posts are not listed.
"""

import html
import logging
import re
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote_plus, urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

# Post slugs are prefixed per novel (e.g. "sna-chapter-12"), so match the
# keyword anywhere in the last path segment. The "chap" stem also catches
# misspellings (slug "sna-chapte-542-2", title "Chapte 542.2"). Illustrations
# and idle-talk posts are not chapters.
_CHAPTER_SLUG_RE = re.compile(r"chap|prologue|side-story|extra", re.IGNORECASE)
_SKIP_SLUG_RE = re.compile(r"illustration|idle-talk|gallery", re.IGNORECASE)
_CHAPTER_TITLE_RE = re.compile(r"chap|prologue|side story|extra", re.IGNORECASE)
# Theme-injected navigation and Patreon promo lines that sit inside chapter bodies.
_NAV_RE = re.compile(r"^(?:previous|next|toc|\s)+$", re.IGNORECASE)
_PATREON_NOTE_RE = re.compile(r"^read .{0,120}(?:on patreon|in advance)", re.IGNORECASE)
_SYNOPSIS_PROMO_RE = re.compile(r"~\s*read chapters?[^~]*~", re.IGNORECASE)
_PLACEHOLDER_COVER = "missingcover"
_LOCKED_RE = re.compile(r"isn.t unlocked yet", re.IGNORECASE)
_STATUS_MAP = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


class NovelonomiconCrawler(WpCategoryTemplate):
    base_url = ["https://novelonomicon.com/"]
    language = "en"

    can_search = True
    novel_url_pattern = r"/novels/([^/?#]+)"
    post_fields = "id,title,link,content"

    def _fetch_categories(self, query: str) -> List[Dict[str, Any]]:
        cats: List[Dict[str, Any]] = []
        page = 1
        while True:
            resp = self.scraper.get(
                f"{self.scraper.origin}wp-json/wp/v2/categories?{query}"
                f"&per_page=100&page={page}&_fields=id,name,slug,count,parent"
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
                url=f"{self.scraper.origin}novels/{c['slug']}/",
                info=f"{c.get('count', 0)} posts",
            )
            for c in cats
            if c.get("count", 0) > 0 and c.get("parent", 0) == 0
        ]

    @staticmethod
    def _is_locked(content_html: str) -> bool:
        text = PageSoup.create(content_html or "", parser="lxml").get_text(" ", strip=True)
        return bool(_LOCKED_RE.search(text)) and len(text) < 400

    @staticmethod
    def _chapter_label(link: str, raw_title: str) -> str:
        slug = urlparse(link).path.rstrip("/").rsplit("/", 1)[-1]
        title = html.unescape(raw_title).strip()
        if _SKIP_SLUG_RE.search(slug):
            return ""
        if not (_CHAPTER_SLUG_RE.search(slug) or _CHAPTER_TITLE_RE.search(title)):
            return ""
        return title or slug.replace("-", " ").title()

    def _novel_fields(self, soup: PageSoup) -> Dict[str, str]:
        fields: Dict[str, str] = {}
        for dt in soup.select("dt"):
            label = dt.get_text(strip=True)
            dd = dt.next_sibling
            if not dd or dd.name != "dd":
                continue
            fields[label] = dd.get_text(" ", strip=True)
        return fields

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author = self._novel_fields(soup).get("Author", "")
        if author:
            novel.author = author

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status = self._novel_fields(soup).get("Status", "")
        if status:
            novel.status = _STATUS_MAP.get(status.lower(), NovelStatus.unknown.value)
        else:
            novel.status = NovelStatus.unknown.value

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one(".ag-novel-home-cover img")
        if cover:
            src = self.absolute_url(str(cover.get("src") or ""))
            if src and _PLACEHOLDER_COVER not in src:
                novel.cover_url = src

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        synopsis = soup.select(".ag-novel-home-synopsis-body p")
        if synopsis:
            text = "\n".join(
                p.get_text(" ", strip=True) for p in synopsis if p.get_text(strip=True)
            )
            novel.synopsis = _SYNOPSIS_PROMO_RE.sub("", text).strip()

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        tags = [a.get_text(" ", strip=True) for a in soup.select(".ag-novel-home-tag")]
        novel.tags = list(dict.fromkeys(t for t in tags if t))

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> Iterable[PageSoup]:
        anchors = []
        for post in self.fetch_chapter_posts():
            link = str(post.get("link") or "")
            raw_title = str((post.get("title") or {}).get("rendered") or "")
            label = self._chapter_label(link, raw_title)
            if not label:
                continue
            content_html = str((post.get("content") or {}).get("rendered") or "")
            if self._is_locked(content_html):
                continue
            anchors.append(tag.new_tag("a", attrs={"href": link}, string=label))
        return anchors

    def download_chapter(self, chapter: Chapter) -> None:
        slug = urlparse(chapter.url).path.rstrip("/").rsplit("/", 1)[-1]
        data = self.scraper.get_json(
            f"{self.scraper.origin}wp-json/wp/v2/posts?slug={slug}&_fields=content"
        )
        if not data:
            raise LNException(f"Chapter not found: {chapter.url}")
        html = str(data[0]["content"]["rendered"])
        if self._is_locked(html):
            raise LNException(f"Chapter is locked: {chapter.url}")
        soup = self.scraper.make_soup(html)
        root = soup.body or soup
        for el in root.find_all(["p", "div", "span"]):
            text = el.get_text(" ", strip=True)
            if _NAV_RE.match(text) or (len(text) < 200 and _PATREON_NOTE_RE.match(text)):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(root)
