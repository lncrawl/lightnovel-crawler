"""warriorlegendtrad.wordpress.com — French fan translations."""

from html import unescape
import logging
import re
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote_plus, unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

SITE = "warriorlegendtrad.wordpress.com"
API = f"https://public-api.wordpress.com/rest/v1.1/sites/{SITE}/"
NOVEL_ROOT_ID = 63618233

TOME_RE = re.compile(r"Tome\s*(\d+)", re.IGNORECASE)
POST_ID_RE = re.compile(r"[?&]p=(\d+)")


class WarriorlegendtradCrawler(CrawlerTemplate):
    base_url = "https://warriorlegendtrad.wordpress.com/"
    language = "fr"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._cats: Optional[List[Dict[str, Any]]] = None

    def _categories(self) -> List[Dict[str, Any]]:
        if self._cats is None:
            data = self.scraper.get_json(f"{API}categories?number=100") or {}
            cats = data.get("categories", [])
            self._cats = cats if isinstance(cats, list) else []
            found = int(data.get("found") or 0)
            if found > len(self._cats):
                logger.warning(
                    "Only %d of %d categories loaded; some novels may be missing",
                    len(self._cats),
                    found,
                )
        return self._cats

    def _novel_cats(self) -> List[Dict[str, Any]]:
        return [
            c
            for c in self._categories()
            if c.get("parent") == NOVEL_ROOT_ID and c.get("post_count", 0) > 0
        ]

    def _novel_url(self, slug: str) -> str:
        return f"{self.scraper.origin.rstrip('/')}/category/{slug}/"

    @staticmethod
    def _clean(text: str) -> str:
        return unescape(text).strip()

    def search(self, query: str) -> Iterable[SearchResult]:
        words = [w.lower() for w in query.split() if w]
        if not words:
            return []
        results: List[SearchResult] = []
        for cat in self._novel_cats():
            name = self._clean(cat["name"])
            if all(word in name.lower() for word in words):
                results.append(SearchResult(title=name, url=self._novel_url(cat["slug"])))
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        slug = unquote(urlparse(self.absolute_url(novel.url)).path.rstrip("/").split("/")[-1])
        cat = next((c for c in self._categories() if c.get("slug") == slug), None)
        if cat is None:
            raise LNException(f"No novel category found for slug '{slug}'")

        novel.title = self._clean(cat["name"])
        novel.synopsis = self._clean(cat.get("description") or "")
        novel.author = ""
        novel.cover_url = ""

        posts: List[Dict[str, Any]] = []
        handle = None
        while True:
            url = (
                f"{API}posts/?category={quote_plus(slug)}&number=100"
                "&order=ASC&order_by=date"
                "&fields=ID,title,URL,date,password,categories"
            )
            if handle:
                url += f"&page_handle={quote_plus(handle)}"
            data = self.scraper.get_json(url) or {}
            batch = data.get("posts", [])
            posts.extend(batch)
            handle = (data.get("meta") or {}).get("next_page")
            if not batch or not handle:
                break

        volumes: Dict[int, int] = {}
        skipped = 0
        untagged = 0
        seen = set()
        for post in posts:
            if post["ID"] in seen:
                continue
            seen.add(post["ID"])
            if post.get("password"):
                skipped += 1
                continue

            vol_id = None
            for cat_name in (c.get("name", "") for c in post.get("categories", {}).values()):
                match = TOME_RE.search(self._clean(cat_name))
                if match:
                    vol_id = int(match.group(1))
                    break
            if vol_id is None:
                untagged += 1
                vol_id = 1
            if vol_id not in volumes:
                volume = novel.add_volume(id=vol_id, title=f"Tome {vol_id}")
                volumes[vol_id] = volume.id

            novel.add_chapter(
                volume=vol_id,
                title=self._clean(post["title"]),
                url=f"{self.scraper.origin.rstrip('/')}/?p={post['ID']}",
            )

        if skipped:
            logger.info("Skipped %d password-protected chapters", skipped)
        if untagged:
            logger.warning("%d chapters have no 'Tome N' category; filed under Tome 1", untagged)

    def download_chapter(self, chapter: Chapter) -> None:
        match = POST_ID_RE.search(self.absolute_url(chapter.url))
        if not match:
            raise LNException(f"No post id in chapter url: {chapter.url}")
        post = self.scraper.get_json(f"{API}posts/{match.group(1)}?fields=content") or {}
        soup = self.scraper.make_soup(post.get("content") or "")
        for tag in soup.select("script, style, iframe, form, .sharedaddy, .jp-relatedposts"):
            tag.decompose()
        chapter.body = self.cleaner.extract_contents(soup.body or soup)
