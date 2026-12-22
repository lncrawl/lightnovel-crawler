"""lightnovel.to - English light/web novel index and reader (Next.js).

Catalogue: the sitemap lists every novel (about 11.9k). Listing and search
use the server-rendered `/novels` and `/search` pages (novel cards).
Novel pages carry JSON-LD (title, author, cover, synopsis, genres, status)
and an RSC payload with the total chapter count. Chapter numbers are
sequential (`/novel/<slug>/chapter-<n>`), so the chapter list is built from
the total. Bodies are server-rendered inside `div.ln-prose`.
Human fan translations (TL notes, "poor translation" reports), not MTL.
"""

import json
import logging
import re
from typing import Any, Dict, List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, NovelStatus, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_CARD_RE = re.compile(r"^/novel/([^/?#]+)$")
_TOTAL_RE = re.compile(r'\\"total\\":(\d+),\\"novelSlug\\":\\"([^\\"]+)\\"')
_LD_BOOK_RE = re.compile(r'\{"@type":"Book".*?\}(?=,\{"@type":"BreadcrumbList")', re.DOTALL)
_PAGE_SIZE = 24


class LightNovelToCrawler(SoupTemplate):
    base_url = ["https://lightnovel.to/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        # Empty ad-slot placeholder inside the chapter body.
        self.cleaner.bad_css.update({"div#frame"})

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _novel_url(self, slug: str) -> str:
        return self.absolute_url(f"/novel/{slug}", self._home())

    def _cards(self, soup: Any) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select('a.ln-ncard[href^="/novel/"]'):
            match = _CARD_RE.match(str(a.get("href", "") or "").split("?")[0])
            if not match or match.group(1) in seen:
                continue
            seen.add(match.group(1))
            img = a.select_one("img[alt]")
            title = str(img["alt"]).strip() if img else match.group(1).replace("-", " ").title()
            results.append(
                SearchResult(
                    title=title,
                    url=self._novel_url(match.group(1)),
                    cover=image_url(self, img),
                )
            )
        return results

    def search(self, query: str) -> List[SearchResult]:
        # /search renders at most one page (24 cards); the search endpoint behind it is
        # not usable from outside the page.
        soup = self.scraper.get_soup(self.absolute_url("/search?q=" + quote_plus(query)))
        return self._cards(soup)[:_PAGE_SIZE]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        book: Dict[str, Any] = {}
        for script in soup.select('script[type="application/ld+json"]'):
            text = script.string or ""
            match = _LD_BOOK_RE.search(text)
            if not match:
                continue
            try:
                book = json.loads(match.group(0))
            except ValueError:
                book = {}
            break

        if not book:
            # Fallback: the JSON-LD block is sometimes inlined in RSC pushes.
            raw = str(soup)
            match = _LD_BOOK_RE.search(raw)
            if match:
                try:
                    book = json.loads(match.group(0))
                except ValueError:
                    book = {}

        novel.title = (book.get("name") or "").strip()
        if not novel.title:
            h1 = soup.select_one("h1")
            if h1:
                novel.title = h1.get_text(" ", strip=True)
        if not novel.title:
            novel.title = novel.url.rstrip("/").rsplit("/", 1)[-1]

        novel.author = ", ".join(
            a.get("name", "").strip()
            for a in (book.get("author") or [])
            if isinstance(a, dict) and a.get("name")
        )

        image = book.get("image")
        if image:
            novel.cover_url = self.absolute_url(str(image), novel.url)

        novel.synopsis = (book.get("description") or "").strip()

        # "Type | Web Novel" next to the status: the edition label.
        type_label = soup.find("span", string=lambda t: t is not None and t.strip() == "Type")
        type_value = type_label.next_sibling if type_label else None
        if type_value:
            novel.edition = type_value.get_text(strip=True)

        genres = [g for g in (book.get("genre") or []) if isinstance(g, str)]
        novel.tags = list(dict.fromkeys(genres))

        # The visible "Status" label tells hiatus apart; JSON-LD says "Incomplete" for it too.
        status_label = soup.find("span", string=lambda t: t is not None and t.strip() == "Status")
        value = status_label.next_sibling if status_label else None
        label_text = value.get_text(strip=True).lower() if value else ""
        status_text = (book.get("creativeWorkStatus") or "").lower()
        if label_text == "ongoing":
            novel.status = NovelStatus.ongoing.value
        elif label_text == "completed":
            novel.status = NovelStatus.completed.value
        elif label_text == "hiatus":
            novel.status = NovelStatus.hiatus.value
        elif "incomplete" in status_text or "ongoing" in status_text:
            novel.status = NovelStatus.ongoing.value
        elif "complete" in status_text:
            novel.status = NovelStatus.completed.value

        # The chapter count is in the RSC payload of the novel page, on the
        # chapter list component keyed by this novel's slug.
        slug = novel.url.rstrip("/").rsplit("/", 1)[-1]
        total = 0
        for m in _TOTAL_RE.finditer(str(soup)):
            if m.group(2) == slug:
                total = int(m.group(1))
                break
        if total <= 0:
            raise LNException("Could not find the chapter count on the novel page")

        novel.add_volume(id=1, title="Volume 1")
        for n in range(1, total + 1):
            novel.add_chapter(
                url=self.absolute_url(f"/novel/{slug}/chapter-{n}", novel.url),
                title=f"Chapter {n}",
                volume=1,
            )
        logger.info("%s: %d chapters", novel.title, len(novel.chapters))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        contents = soup.select_one("div.ln-prose")
        if not contents:
            logger.warning("Chapter body (div.ln-prose) not found: %s", chapter.url)
            return
        contents = self.cleaner.clean_contents(contents)
        # Empty paragraphs leave blank lines at the top of the chapter.
        for p in list(contents.select("p")):
            if not p.get_text(strip=True) and not p.find("img"):
                p.decompose()
        chapter.body = str(contents)
