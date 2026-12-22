"""lunoxscans.com (Lunox Novels) — English translations of Korean web novels.

Next.js site (server-rendered pages) backed by an Adonis API at
``https://api.lunoxscans.com``. Novels are at ``/series/novels/<slug>/`` and
chapters at ``/series/novels/<slug>/chapter-<n>``. Novel metadata comes from
``GET /series/<slug>`` and the full chapter list from
``GET /chapter/all/<slug>`` (newest first, each row carrying a coin
``price``); chapter bodies are in the server-rendered reader
(``[data-reader-text]``).

Paywall is per novel and time-released: chapters with ``price > 0`` are
coin-locked, skipped here and counted in the log, and a locked chapter page
(no reader text) raises ``LNException``. Tallied 2026-12-14 from
``/chapter/all/<slug>`` for 16 novels spanning the catalogue (54 series
listed on the homepage): 5 novels are at least 80% free — all of them 100%
free (a-secretly-capable-child-is-seeking-for-her-dad 413/413,
adopting-the-male-protagonist-changed-the-genre 293/293,
my-possession-became-a-ghost-story 268/268,
the-white-tiger-clans-baby-cotton-ball 304/304,
thought-it-was-the-end-only-to-return-to-a-changed-genre 125/125) — so the
site stays live. The sampled novel Obsessed With Shuelina is 79/352 free
(first 79 chapters; the rest cost 50 coins). The site's own translator
credit line ("This chapter was translated by Lunox Novels.", also
"Lunox Team" / bare "Lunox") opens and closes every free chapter body
and is stripped. A genre/tag in the MangaStream adult set marks the
novel ``is_adult`` ("Mature" alone does not, following that template).

There is no usable site search or series-list API endpoint: the homepage
server-renders a card for every series in the catalogue, so browse returns
those cards and search filters them by title.
"""

import logging
import re
from typing import Any, List, Optional
from urllib.parse import parse_qs, unquote, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
    parse_status,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_API = "https://api.lunoxscans.com"
_CREDIT_RE = re.compile(r"^This chapter was translated by Lunox\b")
#: genre/tag names that mark an 18+ novel (the MangaStream template's set;
#: "Mature" is a general content rating there and does not count)
_ADULT_TERMS = {"adult", "smut", "hentai", "erotica", "r18", "r-18", "r19", "18+"}
_CARD_RE = re.compile(r"^/series/novels/([^/]+)/?$")


class LunoxScansCrawler(CrawlerTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://lunoxscans.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    # -- helpers ------------------------------------------------------- #

    def _slug(self, url: str) -> str:
        path = urlparse(url).path.rstrip("/")
        return unquote(path.rsplit("/", 1)[-1])

    def _api_json(self, path: str) -> Any:
        return self.scraper.get(f"{_API}{path}").json()

    def _novel_url(self, slug: str) -> str:
        return f"{self._home()}series/novels/{slug}"

    @staticmethod
    def _index(chapter: dict[str, Any]) -> float:
        raw = chapter.get("index")
        if isinstance(raw, (int, float, str)):
            try:
                return float(raw)
            except (TypeError, ValueError):
                pass
        m = re.search(r"(\d+(?:\.\d+)?)", str(chapter.get("chapter_slug") or ""))
        return float(m.group(1)) if m else 0.0

    # -- discovery ----------------------------------------------------- #

    def _cards(self) -> List[SearchResult]:
        soup = self.scraper.get_soup(self._home())
        out: List[SearchResult] = []
        by_slug: dict[str, int] = {}
        for a in soup.select("a[href]"):
            m = _CARD_RE.match(urlparse(str(a.get("href") or "")).path)
            if not m:
                continue
            slug = m.group(1)
            # Hero cards carry the title in an <h5>; grid cards carry it
            # only in the cover image's alt text.
            heading = a.select_one("h5")
            img = a.select_one("img")
            title = (
                heading.get_text(" ", strip=True)
                if heading
                else str(img.get("alt") or "").strip()
                if img
                else ""
            )
            if slug in by_slug:
                if title and not out[by_slug[slug]].title:
                    out[by_slug[slug]].title = title
                continue
            if not title:
                continue
            by_slug[slug] = len(out)
            out.append(
                SearchResult(
                    title=title,
                    url=self._novel_url(slug),
                    cover=self._card_cover(img),
                )
            )
        return out

    def _card_cover(self, img: Any) -> Optional[str]:
        url = image_url(self, img) if img is not None else None
        if not url:
            return None
        # Homepage cards use the Next image proxy; unwrap the original.
        if "/_next/image?" in url:
            target = parse_qs(urlparse(url).query).get("url", [None])[0]
            if target:
                return unquote(target)
        return url

    def search(self, query: str) -> List[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        return [r for r in self._cards() if q in r.title.lower()][:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = self._slug(novel.url)
        detail = self._api_json(f"/series/{slug}")
        if not isinstance(detail, dict) or not detail.get("title"):
            raise LNException(f"No series found for slug '{slug}'")
        novel.title = str(detail["title"]).strip()
        if detail.get("thumbnail"):
            novel.cover_url = str(detail["thumbnail"])
        if detail.get("description"):
            novel.synopsis = str(detail["description"]).strip()
        if detail.get("author"):
            novel.author = str(detail["author"]).strip()
        novel.alternative_titles = [
            name.strip()
            for name in re.split(r"\r?\n", str(detail.get("alternative_names") or ""))
            if name.strip() and name.strip() != novel.title
        ]
        genres: List[str] = []
        tags: List[str] = []
        for term in detail.get("tags") or []:
            name = str(term.get("name") or "").strip()
            if not name:
                continue
            if str(term.get("type") or "").lower() == "genre":
                genres.append(name)
            else:
                tags.append(name)
        novel.genres = genres
        novel.tags = tags
        if any(t.lower() in _ADULT_TERMS for t in [*genres, *tags]):
            novel.is_adult = True
        status = str(detail.get("status") or "").strip()
        novel.status = parse_status(status.lower()) or NovelStatus.unknown.value

        rows = self._api_json(f"/chapter/all/{slug}")
        chapters = sorted(rows or [], key=self._index)
        locked = 0
        seen: set[str] = set()
        for row in chapters:
            chapter_slug = str(row.get("chapter_slug") or "").strip()
            if not chapter_slug or chapter_slug in seen:
                continue
            seen.add(chapter_slug)
            price = row.get("price")
            try:
                is_locked = float(price) != 0 if price is not None else False
            except (TypeError, ValueError):
                is_locked = bool(price)
            if is_locked:
                locked += 1
                continue
            novel.add_chapter(
                title=str(row.get("chapter_name") or "").strip(),
                url=f"{self._novel_url(slug)}/{chapter_slug}",
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)

    # -- chapters ------------------------------------------------------ #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("[data-reader-text]")
        if not body:
            # Coin-locked pages render no reader text (paywall box only).
            raise LNException(f"Locked chapter: {chapter.url}")
        for p in body.find_all("p"):
            if _CREDIT_RE.match(p.get_text(" ", strip=True)):
                p.decompose()
        chapter.body = self.cleaner.extract_contents(body)
