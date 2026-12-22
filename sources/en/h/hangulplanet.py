"""HangulPlanet (hangulplanet.com) — human English translations of Korean web novels.

Next.js App Router site read through the rendered HTML:

- novel metadata from the JSON-LD ``Book`` block (title, author, cover, genres,
  keywords, alternate names, status); synopsis from the "Synopsis" section;
- chapter list from the ``a.rounded-2xl`` rows, paged with ``?cpage=N``
  (about 50 per page, newest first);
- chapter body from ``div.reader-prose`` inside ``article[data-reader-article]``.

Catalog: ``/browse`` lists every novel on a single page, and ``/browse?q=``
filters it server-side, so it serves as the site search.
"""

import json
import logging
import re
from typing import Dict, Iterable, List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_NOVEL_PATH_RE = re.compile(r"^/novel/([a-z0-9-]+)/?$")
_CPAGE_RE = re.compile(r"[?&]cpage=(\d+)")
_PREMIUM_RE = re.compile(r"Premium chapters\s*\(\s*(\d+)\s*\)", re.IGNORECASE)
_SYNOPSIS_LABEL_RE = re.compile(r"^\s*Synopsis\s*$", re.IGNORECASE)
_PROMO_HREF_RE = re.compile(r"discord\.(gg|com)|patreon\.com|ko-fi\.com", re.IGNORECASE)
_DIVIDER_RE = re.compile(r"[\s⚬─━═✧✦★☆※*~\-_=·•◆◇◈]*")
_MAX_CHAPTER_PAGES = 30

_STATUSES = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "complete": "Completed",
    "finished": "Completed",
    "hiatus": "Hiatus",
    "dropped": "Hiatus",
}


def _names(value: object) -> List[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, dict):
        return _names(value.get("name"))
    if isinstance(value, list):
        out: List[str] = []
        for item in value:
            out.extend(_names(item))
        return out
    return []


def _split_keywords(value: object) -> List[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [k.strip() for k in str(value or "").split(",") if k.strip()]


class HangulPlanetCrawler(SoupTemplate):
    base_url = ["https://hangulplanet.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _json_ld_book(self, soup: PageSoup) -> Dict[str, object]:
        for tag in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(tag.get_text() or "")
            except (ValueError, TypeError):
                continue
            for item in data if isinstance(data, list) else [data]:
                if isinstance(item, dict) and item.get("@type") == "Book":
                    return item
        return {}

    def _browse_cards(self, query: str = "") -> List[SearchResult]:
        url = f"{self.scraper.origin}browse"
        if query:
            url += "?q=" + quote_plus(query)
        soup = self.scraper.get_soup(url)

        results: List[SearchResult] = []
        seen = set()
        for a in soup.select('a[href^="/novel/"]'):
            match = _NOVEL_PATH_RE.match(str(a.get("href") or "").split("?")[0].split("#")[0])
            if not match or match.group(1) in seen:
                continue
            title_tag = a.select_one("h2")
            title = " ".join(title_tag.text.split()) if title_tag else ""
            if not title:
                continue
            seen.add(match.group(1))
            rating = a.select_one("p")
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(str(a.get("href") or "").split("?")[0]),
                    info=" ".join(rating.text.split()) if rating else "",
                    cover=image_url(self, a.select_one("img")),
                )
            )
        return results

    def _chapter_rows(self, soup: PageSoup, slug: str) -> List[tuple]:
        rows: List[tuple] = []
        pattern = re.compile(rf"^/novel/{re.escape(slug)}/chapter-(\d+)/?$")
        for a in soup.select('a[href*="/chapter-"]'):
            href = str(a.get("href") or "").split("?")[0].split("#")[0]
            match = pattern.match(href)
            if not match:
                continue
            title_tag = a.select_one("span.line-clamp-1")
            title = " ".join(title_tag.text.split()) if title_tag else ""
            rows.append((int(match.group(1)), self.absolute_url(href), title))
        return rows

    @staticmethod
    def _premium_count(soup: PageSoup) -> int:
        match = _PREMIUM_RE.search(soup.get_text())
        return int(match.group(1)) if match else 0

    @staticmethod
    def _chapter_page_count(soup: PageSoup) -> int:
        pages = [1]
        for a in soup.select('a[href*="cpage="]'):
            match = _CPAGE_RE.search(str(a.get("href") or ""))
            if match:
                pages.append(int(match.group(1)))
        return min(max(pages), _MAX_CHAPTER_PAGES)

    @staticmethod
    def _synopsis(soup: PageSoup) -> str:
        if not soup.tag:
            return ""
        label = soup.tag.find(string=_SYNOPSIS_LABEL_RE)
        if label is None:
            return ""
        node = label.find_parent()
        for _ in range(4):
            if node is None:
                break
            paras = [" ".join(p.get_text().split()) for p in node.find_all("p")]
            paras = [p for p in paras if p]
            if paras:
                return "\n".join(paras)
            node = node.find_parent()
        return ""

    def search(self, query: str) -> Iterable[SearchResult]:
        return self._browse_cards(query)

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        book = self._json_ld_book(soup)
        if not book:
            raise LNException("Novel metadata (JSON-LD Book) not found")

        base = novel.url.split("?")[0].split("#")[0].rstrip("/")
        slug = base.rsplit("/novel/", 1)[-1]
        if not re.fullmatch(r"[a-z0-9-]+", slug):
            raise LNException(f"Unexpected novel URL: {novel.url}")

        novel.title = str(book.get("name") or "").strip()
        if not novel.title:
            h1 = soup.select_one("h1")
            novel.title = " ".join(h1.text.split()) if h1 else ""

        novel.author = ", ".join(dict.fromkeys(_names(book.get("author"))))

        cover = book.get("image")
        if isinstance(cover, list):
            cover = cover[0] if cover else None
        if isinstance(cover, dict):
            cover = cover.get("url")
        if cover:
            novel.cover_url = self.absolute_url(str(cover))
        else:
            meta = soup.select_one('meta[property="og:image"]')
            novel.cover_url = (
                self.absolute_url(str(meta.get("content") or ""))
                if meta and meta.get("content")
                else ""
            )

        novel.synopsis = self._synopsis(soup)

        tags = _names(book.get("genre")) + _split_keywords(book.get("keywords"))
        novel.tags = list(dict.fromkeys(t for t in tags if t))

        alt = [a for a in _split_keywords(book.get("alternateName")) if a != novel.title]
        novel.alternative_titles = list(dict.fromkeys(alt))

        status = str(book.get("creativeWorkStatus") or "").strip().lower()
        novel.status = _STATUSES.get(status, "Unknown")

        found: Dict[int, tuple] = {}
        pages = self._chapter_page_count(soup)
        for page in range(1, pages + 1):
            page_soup = (
                soup
                if page == 1
                else self.scraper.get_soup(f"{novel.url.split('?')[0]}?cpage={page}")
            )
            added = 0
            for number, url, title in self._chapter_rows(page_soup, slug):
                if number not in found:
                    found[number] = (url, title)
                    added += 1
                elif not found[number][1] and title:
                    found[number] = (found[number][0], title)
            if added == 0:
                break

        premium = self._premium_count(soup)
        total = len(found) + premium
        if premium:
            logger.info(
                "%s: skipped %d premium/early-access chapter(s) (locked for logged-out readers)",
                novel.title,
                premium,
            )
        if total and premium * 2 > total:
            logger.warning(
                "%s: more than half of the chapters are locked (%d of %d)",
                novel.title,
                premium,
                total,
            )

        novel.chapters = [
            Chapter(id=index, url=found[number][0], title=found[number][1])
            for index, number in enumerate(sorted(found), start=1)
        ]

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("article[data-reader-article] div.reader-prose") or soup.select_one(
            "div.reader-prose"
        )
        if not body:
            raise LNException(f"Chapter body not found: {chapter.url}")
        for para in body.find_all("p"):
            text = " ".join(para.get_text().split())
            if para.find("a", href=_PROMO_HREF_RE) or _DIVIDER_RE.fullmatch(text):
                para.decompose()
        chapter.body = self.cleaner.extract_contents(body)
