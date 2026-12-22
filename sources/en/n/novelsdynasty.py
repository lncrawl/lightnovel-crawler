"""Novels Dynasty (novelsdynasty.com) - English translations of Japanese/Chinese/Korean
web novels on a custom WordPress theme (no REST post types for novels/chapters).

Novel pages at ``/novel/<slug>/``, chapters at ``/chapters/<slug>/``. The newest
chapters carry a gem price and are locked; those are skipped and counted, and
locking is also checked on the chapter body.
"""

import logging
import re
from typing import Any, Dict, List
from urllib.parse import quote_plus, urljoin

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_ORIGINALS = {"japanese", "chinese", "korean", "english"}
_WEEKDAY = re.compile(r"monday|tuesday|wednesday|thursday|friday|saturday|sunday", re.IGNORECASE)
_RATING = re.compile(r"^[\d.]+$")


def _status(text: str) -> str:
    t = (text or "").lower()
    if "complet" in t:
        return NovelStatus.completed.value
    if "ongoing" in t:
        return NovelStatus.ongoing.value
    if "hiatus" in t or "paused" in t or "dropped" in t:
        return NovelStatus.hiatus.value
    return NovelStatus.unknown.value


class NovelsDynastyCrawler(SoupTemplate):
    base_url = ["https://novelsdynasty.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    novel_title_selector = "h1"
    chapter_body_selector = "#reading-content, div.chapter-content"

    def _novel_cards(self, soup: PageSoup) -> List[SearchResult]:
        seen: Dict[str, Dict[str, Any]] = {}
        order: List[str] = []
        base = self.scraper.origin
        for a in soup.select('a[href*="/novel/"]'):
            href = str(a.get("href", ""))
            url = urljoin(base, href)
            if not re.search(r"/novel/[^/?#]+/?$", url):
                continue
            if url not in seen:
                seen[url] = {"title": "", "cover": None}
                order.append(url)
            rec = seen[url]
            img = a.find("img")
            if img is not None:
                alt = str(img.get("alt") or "").strip()
                if alt:
                    rec["title"] = alt
                if rec["cover"] is None:
                    cover = image_url(self, img)
                    if cover:
                        rec["cover"] = cover
            if not rec["title"]:
                text = a.get_text(" ", strip=True)
                if text and text != "Read Novel":
                    rec["title"] = text
        out: List[SearchResult] = []
        for url in order:
            title = seen[url]["title"]
            if not title:
                continue
            # Home cards prefix the title with view/rating/status lines.
            title = re.sub(r"^(👁️?|⭐|Ongoing|Completed|Coming Up)\b[^A-Za-z]*", "", title)
            title = re.sub(r"\s+", " ", title).strip()
            if not title or len(title) > 200:
                continue
            out.append(SearchResult(title=title, url=url, cover=seen[url]["cover"]))
        return out

    def search(self, query: str) -> List[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}?s={quote_plus(query)}")
        return self._novel_cards(soup)[:50]

    def _chips(self, soup: PageSoup) -> List[str]:
        h1 = soup.find("h1")
        if not h1:
            return []
        header = h1.parent
        return [
            s.get_text(" ", strip=True)
            for s in header.select(":scope > div span")
            if s.get_text(" ", strip=True)
        ]

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        for chip in self._chips(soup):
            if chip.lower() in ("ongoing", "completed", "hiatus"):
                novel.status = _status(chip)
                break

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        translators = [
            c
            for c in self._chips(soup)
            if c.lower() not in _ORIGINALS
            and c.lower() not in ("ongoing", "completed", "hiatus", "bookmark")
            and not c.startswith("#")
            and not c.startswith("🤍")
            and not _WEEKDAY.search(c)
            and not _RATING.match(c)
            and "📅" not in c
        ]
        if translators:
            novel.translators = translators[:1]

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        h1 = soup.find("h1")
        if not h1:
            return
        # Cover: the sharp foreground img (a blurred copy is the background).
        root = h1.parent
        for _ in range(3):
            parent = root.parent
            if not parent:
                break
            root = parent
        for img in root.find_all("img"):
            classes = str(img.get("class") or "").split()
            if "opacity-20" in classes or "blur-2xl" in classes:
                continue
            src = image_url(self, img)
            if src:
                novel.cover_url = src
                break

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        h1 = soup.find("h1")
        if not h1:
            return
        prose = h1.parent.select_one("div.prose")
        if prose:
            paras = [p.get_text(" ", strip=True) for p in prose.find_all("p")]
            text = "\n\n".join(p for p in paras if p)
            novel.synopsis = text or prose.get_text(" ", strip=True)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        h1 = soup.find("h1")
        if not h1:
            return
        tags = [
            s.get_text(" ", strip=True).lstrip("#").strip()
            for s in h1.parent.find_all("span")
            if s.get_text(" ", strip=True).startswith("#")
        ]
        novel.tags = list(dict.fromkeys(t for t in tags if t))

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        locked = 0
        rows = []
        for li in soup.select("#chapters li.chapter-item"):
            a = li.find("a", href=True)
            if not a:
                continue
            if "💎" in li.get_text():
                locked += 1
                continue
            h3 = li.find("h3")
            title = h3.get_text(" ", strip=True) if h3 else a.get_text(" ", strip=True)
            try:
                order = int(str(li.get("data-order")))
            except (TypeError, ValueError):
                order = 0
            rows.append((order, str(a.get("href")), title))
        rows.sort(key=lambda r: r[0])
        volume = novel.add_volume(id=1, title="Volume 1")
        seen_urls = set()
        for _, url, title in rows:
            full = urljoin(self.scraper.origin, url)
            if full in seen_urls:
                continue
            seen_urls.add(full)
            novel.add_chapter(title=title, url=full, volume=volume.id)
        if locked:
            logger.info("Skipped %d gem-locked chapter(s) of %s", locked, novel.url)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            raise LNException(f"Chapter body not found: {chapter.url}")
        text = soup.get_text(" ", strip=True)
        if "Premium Chapter" in text or "This chapter is locked" in text:
            raise LNException(f"Locked chapter: {chapter.url}")
        marker = soup.find(id="bsf_rt_marker")
        if marker:
            marker.decompose()
        for el in soup.select('[class*="support-banner"]'):
            el.decompose()
        chapter.body = self.cleaner.extract_contents(soup)
