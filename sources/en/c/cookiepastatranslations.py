"""Cookiepasta Translations (cookiepastatranslations.com). WordPress (Neve/Solace theme), human English.

Catalog: /novel/ archive (5 novels); search: /?s=. Novel page: cover, author, genre, blurb and a
chapter table with titles. Chapter list: chapter-sitemap.xml grouped by novel slug (/<novel>/ch-N/).
Some chapters are filed under a legacy /chapter/<initials>-N/ URL, where <initials> is the first
letter of each word in the novel slug. Body: div.chapter-content.
Site header totals (e.g. 1489 for Portable Space) are larger than the published chapters; the
missing numbers return 404, so only published chapters are listed.
"""

import re
from typing import Dict, List, Optional
from urllib.parse import quote_plus

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    PageSoup,
    SearchResult,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

NON_NOVEL = {"about-us", "privacy-policy", "tos", "novel", "chapter", "category"}


def _initials(slug: str) -> str:
    """Legacy chapter prefix of a novel slug: its word initials, e.g. "portable-space" -> "ps"."""
    return "".join(word[0] for word in slug.split("-") if word)


def _chapter_number(url: str, slug: str, home: str, legacy_ok: bool) -> Optional[int]:
    """Chapter number if url belongs to novel `slug`, else None.

    A legacy URL has no slug, so it counts only when `legacy_ok` (the initials are unique in the catalog).
    """
    path = url.replace(home, "")
    legacy = re.fullmatch(r"chapter/([a-z0-9]+)-(\d+)/", path)
    if legacy and legacy_ok and legacy.group(1) == _initials(slug):
        return int(legacy.group(2))
    normal = re.fullmatch(r"([a-z0-9-]+)/ch-(\d+)/", path)
    if normal and normal.group(1) == slug:
        return int(normal.group(2))
    return None


class CookiePastaCrawler(CrawlerTemplate):
    base_url = ["https://cookiepastatranslations.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _cards(self, soup: PageSoup) -> List[SearchResult]:
        out: List[SearchResult] = []
        for a in soup.select("main article a.thumbnail-link-grids"):
            href = str(a.get("href", "") or "")
            path = href.replace(self._home, "").strip("/")
            if not path or "/" in path or path in NON_NOVEL:
                continue
            img = a.find("img")
            out.append(
                SearchResult(
                    title=(str(img.get("alt") or "") if img else "").strip() or path,
                    url=self._home + path + "/",
                    cover=(image_url(self, img, page_url=self._home) if img else ""),
                )
            )
        return out

    def search(self, query: str) -> List[SearchResult]:
        return self._cards(self.scraper.get_soup(f"{self._home}?s={quote_plus(query)}"))[:50]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        title = soup.select_one("h1.novel-title")
        novel.title = " ".join(title.get_text(" ", strip=True).split()) if title else ""
        author = soup.select_one("p.novel-author")
        author_text = " ".join(author.get_text(" ", strip=True).split()) if author else ""
        novel.author = author_text.removeprefix("by ").strip()
        cover = soup.select_one(".novel-cover img")
        novel.cover_url = image_url(self, cover, page_url=novel.url) if cover else ""
        intro = soup.select_one(".novel-intro")
        if intro:
            paras = (" ".join(p.get_text(" ", strip=True).split()) for p in intro.select("p"))
            novel.synopsis = "\n".join(t for t in paras if t)
        genre_tag = soup.select_one("span.novel-genre")
        genre_text = " ".join(genre_tag.get_text(" ", strip=True).split()) if genre_tag else ""
        genre = genre_text.removeprefix("Genre:").strip()
        novel.tags = [genre] if genre else []

        # Chapter table on the novel page (titles) and the sitemap (which has gaps
        # and duplicates, e.g. Portable Space 158-166) are merged by chapter number.
        titles: Dict[str, str] = {}
        for a in soup.select("div.table-row a.chapter-link"):
            titles[str(a["href"])] = " ".join(a.get_text(" ", strip=True).split())
        sitemap = self.scraper.get(self._home + "chapter-sitemap.xml").text
        slug = novel.url.rstrip("/").split("/")[-1]
        catalog = [
            r.url.rstrip("/").split("/")[-1]
            for r in self._cards(self.scraper.get_soup(f"{self._home}novel/"))
        ]
        legacy_ok = slug in catalog and [_initials(s) for s in catalog].count(_initials(slug)) == 1
        urls: Dict[int, str] = {}
        for loc in list(titles) + re.findall(r"<loc>([^<]+)</loc>", sitemap):
            num = _chapter_number(loc, slug, self._home, legacy_ok)
            if num is not None:
                urls.setdefault(num, loc)
        novel.add_volume(id=1)
        for i, n in enumerate(sorted(urls), 1):
            novel.add_chapter(id=i, url=urls[n], title=titles.get(urls[n], ""), volume=1)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("div.chapter-content")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        # Leading title line (<h2>/<h3>, or "Chapter N: <title>" paragraph) repeats the TOC title.
        first = body.find(True)
        if first:
            text = " ".join(first.get_text(" ", strip=True).split())
            if (
                first.name in ("h2", "h3")
                or (
                    first.name == "p" and (re.match(r"Chapter \d+:", text) or text == chapter.title)
                )
            ) and len(text) < 150:
                first.decompose()
        chapter.body = self.cleaner.extract_contents(body)
