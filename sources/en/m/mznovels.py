"""mznovels.com - Django site; novels at /novel/<id>/, chapters at /novel/<id>/chapter/<n>/.

Chapter bodies are only served to logged-in readers: guests get a
"You need to be logged in" popup and no text. A free account is enough.

Chapter list: ``ul.chapter-list`` on the novel page, 18 per page via ``?page=N``.
The ``<n>`` in the chapter URL is the site's internal order, so chapters are
sorted by it. Body text is plain text, one blank line between paragraphs.
"""

import json
import logging
import re
from typing import Dict, List, Optional
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

# Safety cap only: paging stops at the first page that adds no chapter (longest novel: 26 pages).
CHAPTER_PAGE_CAP = 200
SEARCH_PAGE_CAP = 5
_LOGIN_POPUP = "You need to be logged in"
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


class MZNovelsCrawler(SoupTemplate):
    base_url = ["https://mznovels.com/"]
    language = "en"
    can_login = True
    can_search = True
    request_rate_limit = 1

    novel_title_selector = "h1.novel-title"
    novel_cover_selector = 'meta[property="og:image"]'
    novel_synopsis_selector = ".novel-summary .summary-text"
    chapter_body_selector = "div.formatted-content"

    def login(self, username_or_email: str, password_or_token: str) -> None:
        if not username_or_email or not password_or_token:
            raise LNException("Missing mznovels credentials")
        # Keep the trailing slash: the slashless POST gets a 301 and the login is lost.
        url = f"{self.scraper.origin}accounts/login/"
        soup = self.scraper.get_soup(url)
        token = soup.select_one('input[name="csrfmiddlewaretoken"]')
        if not token or not token.get("value"):
            raise LNException("mznovels login form has no CSRF token")
        response = self.scraper.submit_form(
            url,
            data={
                "csrfmiddlewaretoken": token["value"],
                "login": username_or_email,
                "password": password_or_token,
                "remember": "on",
            },
        )
        if "/accounts/login" in response.url:
            raise LNException("mznovels login failed: credentials rejected")
        logger.info("Logged in to mznovels")

    def _cards(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        for a in soup.select("a.search-result-title-link"):
            href = a.get("href")
            title = " ".join(a.get_text(" ").split())
            if href and title:
                results.append(SearchResult(title=title, url=self.absolute_url(href)))
        return results

    def _paged(self, path: str, cap: int, offset: int, limit: int) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        base = self.scraper.origin.rstrip("/")
        for page in range(1, cap + 1):
            sep = "&" if "?" in path else "?"
            url = f"{base}{path}{sep}page={page}"
            fresh: List[SearchResult] = []
            for card in self._cards(self.scraper.get_soup(url)):
                if card.url not in seen:
                    seen.add(card.url)
                    fresh.append(card)
            if not fresh:
                break
            results.extend(fresh)
            if len(results) >= offset + limit:
                break
        return results[offset : offset + limit]

    def search(self, query: str) -> List[SearchResult]:
        return self._paged(f"/search/?q={quote(query)}", SEARCH_PAGE_CAP, 0, 50)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author = soup.select_one("p.novel-author a")
        name = " ".join(author.get_text(" ").split()) if author else ""
        site = soup.select_one('meta[property="og:site_name"]')
        site_name = str(site.get("content") or "").strip() if site else ""
        if name and name.casefold() != site_name.casefold():
            novel.author = name

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        summary = soup.select_one(self.novel_synopsis_selector)
        if summary:
            novel.synopsis = summary.get_text("\n", strip=True)

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status = soup.select_one(".status-indicator")
        word = status.get_text(strip=True).lower() if status else ""
        novel.status = _STATUS.get(word, NovelStatus.unknown.value)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        genres: List[str] = []
        match = re.search(r'"genre":\s*(\[[^\]]*\])', str(soup))
        if match:
            try:
                genres = [str(g) for g in json.loads(match.group(1))]
            except ValueError:
                genres = []
        novel.tags = genres
        novel.is_adult = "Adult" in genres

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> List[PageSoup]:
        found: Dict[int, PageSoup] = {}
        base = self.absolute_url(novel.url).rstrip("/")
        for page in range(1, CHAPTER_PAGE_CAP + 1):
            soup = self.scraper.get_soup(f"{base}/?page={page}")
            new = 0
            for a in soup.select("ul.chapter-list a.chapter-link"):
                href = str(a.get("href") or "")
                match = re.search(r"/chapter/(\d+)/?$", href)
                if not match:
                    continue
                idx = int(match.group(1))
                if idx in found:
                    continue
                found[idx] = a
                new += 1
            if not new:
                break
        else:
            logger.warning(
                "mznovels: chapter list hit the %d-page cap; it may be incomplete",
                CHAPTER_PAGE_CAP,
            )
        return [found[idx] for idx in sorted(found)]

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        if _LOGIN_POPUP in soup.get_text(" "):
            raise LNException("mznovels: session is not logged in, chapter body withheld")
        body = soup.select_one(self.chapter_body_selector)
        if not body:
            raise LNException(f"mznovels: no chapter text on {chapter.url}")
        paras = [" ".join(block.split()) for block in re.split(r"\n\s*\n", body.get_text("\n"))]
        chapter.body = "".join(f"<p>{p}</p>" for p in paras if p)
