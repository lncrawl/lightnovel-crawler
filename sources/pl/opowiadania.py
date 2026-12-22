"""opowiadania.pl - Polish original short stories and serialized fiction.

Server-rendered Next.js app. The catalogue lives at ``/katalog`` and a text's
description page at ``/opowiadania/<slug>``, with its reader at
``/czytaj/<slug>``. Reader pages embed the story metadata in JSON-LD and render
the text inside ``.reader-copy``. Anonymous readers only get the first 50% of
each text, so the source is login-gated; locked texts are rejected.
"""

import json
import logging
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote, urlparse

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


class OpowiadaniaCrawler(SoupTemplate):
    base_url = "https://opowiadania.pl/"
    language = "pl"
    can_login = True
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._logged_in = False

    # -- auth ---------------------------------------------------------- #

    def login(self, username_or_email: str, password_or_token: str) -> None:
        if not username_or_email or not password_or_token:
            raise LNException("Missing opowiadania.pl credentials")
        origin = self.scraper.origin
        csrf = (self.scraper.get_json(f"{origin}api/session/csrf") or {}).get("csrfToken", "")
        if not csrf:
            raise LNException("opowiadania.pl: no CSRF token from /api/session/csrf")
        self.scraper.headers["X-CSRF-Token"] = csrf
        response = self.scraper.post(
            f"{origin}api/session/login",
            json={"email": username_or_email, "password": password_or_token},
        )
        try:
            data = response.json()
        except (ValueError, TypeError):
            data = {}
        user = data.get("user") if isinstance(data, dict) else None
        if response.status_code != 200 or not isinstance(user, dict):
            message = data.get("message") if isinstance(data, dict) else None
            raise LNException(
                f"opowiadania.pl login failed (HTTP {response.status_code}): "
                f"{message or 'no session'}"
            )
        self._logged_in = True
        logger.info("Logged in to opowiadania.pl as %s", user.get("displayName") or "user")

    def _require_login(self) -> None:
        if not self._logged_in:
            raise LNException("opowiadania.pl requires an account to read full texts")

    # -- helpers ------------------------------------------------------- #

    @staticmethod
    def _slug(url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if len(parts) >= 2 and parts[0] in ("czytaj", "opowiadania"):
            return parts[1]
        return parts[-1] if parts else ""

    @staticmethod
    def _ld_json(soup: PageSoup, kind: str) -> Dict[str, Any]:
        for tag in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(tag.string or "")
            except (TypeError, ValueError):
                continue
            if isinstance(data, dict) and data.get("@type") == kind:
                return data
        return {}

    @staticmethod
    def _is_locked(soup: PageSoup) -> bool:
        return bool(soup.select_one("aside.paywall")) or bool(
            soup.select_one(".reader-ending--preview")
        )

    def _search_result(self, card: PageSoup) -> Optional[SearchResult]:
        link = card.select_one("h3.story-cover__title a[href]")
        if not link or not link.get("href"):
            return None
        author = card.select_one(".story-cover__author")
        meta = card.select_one(".story-cover__meta")
        info = " | ".join(part.get_text(" ", strip=True) for part in (author, meta) if part)
        return SearchResult(
            title=str(link.get("title") or link.get_text(" ", strip=True)),
            url=self.absolute_url(link["href"]),
            info=info,
        )

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        self._require_login()
        soup = self.scraper.get_soup(f"{self.scraper.origin}katalog?q={quote(query)}")
        results: List[SearchResult] = []
        for card in soup.select(".story-cover"):
            item = self._search_result(card)
            if item is not None:
                results.append(item)
        return results

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        self._require_login()
        novel.language = novel.language or self.language
        slug = self._slug(novel.url)
        if not slug:
            raise LNException(f"Cannot determine story slug from {novel.url!r}")
        reader_url = f"{self.scraper.origin}czytaj/{slug}"
        soup = self.scraper.get_soup(reader_url)

        if self._is_locked(soup):
            logger.warning(
                "Locked for this account (paid or monthly full-read pool used up): %s",
                slug,
            )
            raise LNException(f"opowiadania.pl text {slug!r} is locked for this account")

        article = self._ld_json(soup, "Article")
        novel.title = article.get("headline") or ""
        if not novel.title:
            heading = soup.select_one("article.reader-paper h1")
            if heading:
                novel.title = heading.get_text(" ", strip=True)
        novel.synopsis = article.get("description") or ""

        author = article.get("author") or {}
        novel.author = author.get("name", "") if isinstance(author, dict) else ""
        if not novel.author:
            byline = soup.select_one(".reader-byline a[href^='/autorzy/']")
            if byline:
                novel.author = byline.get_text(" ", strip=True)

        genres: List[str] = []
        breadcrumbs = self._ld_json(soup, "BreadcrumbList")
        for entry in breadcrumbs.get("itemListElement") or []:
            name = (entry.get("name") or "").strip()
            if entry.get("position") == 3 and name:
                genres.append(name)
        if not genres:
            eyebrow = soup.select_one(".reader-heading .eyebrow")
            if eyebrow:
                parts = eyebrow.get_text(" ", strip=True).split("·")
                genres.extend(
                    part.strip() for part in parts if part.strip() and "czytania" not in part
                )
        novel.tags = genres

        novel.add_chapter(title=novel.title or "Story", url=reader_url)

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        self._require_login()
        soup = self.scraper.get_soup(chapter.url)
        if self._is_locked(soup):
            raise LNException(
                f"opowiadania.pl text {self._slug(chapter.url)!r} is locked for this account"
            )
        body = soup.select_one("article.reader-paper .reader-copy")
        if not body:
            raise LNException(f"opowiadania.pl: no reader text at {chapter.url}")
        text = self.cleaner.extract_contents(body)
        if not text.strip():
            raise LNException(f"opowiadania.pl: empty reader text at {chapter.url}")
        chapter.body = text
