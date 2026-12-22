"""SM Tamil Novels (smtamilnovels.com) - original Tamil serial stories.

The site is a WordPress install. Each chapter of a serial is a plain blog
post whose slug ends in the chapter number (``kattangal-4``); the post body
is served by the open WordPress REST API (the HTML page is Elementor-rendered
and does not always contain the text). A novel is therefore the set of posts
sharing one slug base, and a chapter URL maps to the post with that slug.
"""

import html
import logging
import re
from typing import Any, Dict, List
from urllib.parse import unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

API = "https://www.smtamilnovels.com/wp-json/wp/v2"
_POST_FIELDS = "id,slug,link,title,categories,tags"


def _unescape(text: str) -> str:
    return html.unescape(text or "").strip()


def _strip_chapter(title: str) -> str:
    """Drop a trailing chapter number: 'Kattangal - 17' -> 'Kattangal'."""
    return re.sub(r"[\s\-–—]*\d+\s*$", "", _unescape(title)).strip()


def _base_slug(slug: str) -> str:
    slug = unquote(slug or "").strip("/")
    return re.sub(r"-\d+$", "", slug)


def _chapter_no(slug: str) -> int:
    match = re.search(r"-(\d+)$", unquote(slug or ""))
    return int(match.group(1)) if match else 0


def _chapter_key(post: Dict[str, Any]) -> Any:
    """Reading order from the title: 'ஆட்டம்-45(2)' -> (45, 2)."""
    title = _unescape(post["title"]["rendered"])
    match = re.search(r"(\d+)\s*(?:\((\d+)\))?\s*$", title)
    if match:
        return int(match.group(1)), int(match.group(2) or 0)
    return _chapter_no(post["slug"]), 0


class SmTamilNovelsCrawler(CrawlerTemplate):
    base_url = [
        "https://www.smtamilnovels.com/",
        "https://smtamilnovels.com/",
    ]
    language = "ta"
    has_manga = False
    has_mtl = False
    can_search = True

    # -- REST helpers -------------------------------------------------- #

    def _api(self, path: str, **params: Any) -> Any:
        return self.scraper.get_json(f"{API}{path}", params=params)

    @staticmethod
    def _slug_from_url(url: str) -> str:
        return unquote(urlparse(url or "").path.strip("/").rsplit("/", 1)[-1])

    def _post(self, slug: str) -> Dict[str, Any]:
        posts = self._api("/posts", slug=slug, per_page=1, _fields=_POST_FIELDS)
        if not posts:
            raise LNException(f"No WordPress post found for slug: {slug}")
        return posts[0]

    def _series(self, post: Dict[str, Any]) -> List[Dict[str, Any]]:
        """All posts sharing this post's slug base, oldest chapter first."""
        base = _strip_chapter(_unescape(post["title"]["rendered"]))
        found = self._api(
            "/posts",
            search=base,
            per_page=100,
            _fields=_POST_FIELDS,
        )
        target = _base_slug(post["slug"])
        siblings = [p for p in found if _base_slug(p["slug"]) == target]
        siblings.sort(key=_chapter_key)
        return siblings

    def _terms(self, post: Dict[str, Any]) -> List[str]:
        names: List[str] = []
        for taxonomy in ("tags", "categories"):
            ids = [str(i) for i in post.get(taxonomy) or []]
            if not ids:
                continue
            try:
                terms = self._api(
                    f"/{taxonomy}",
                    include=",".join(ids),
                    per_page=100,
                    _fields="name",
                )
            except Exception as e:
                logger.debug("sm_tamil_novels term lookup failed: %s", e)
                continue
            for term in terms:
                name = _unescape(term.get("name", ""))
                if name and name.lower() != "uncategorized" and name not in names:
                    names.append(name)
        return names

    # -- search -------------------------------------------------------- #

    def _dedupe(self, posts: List[Dict[str, Any]]) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for post in posts:
            base = _strip_chapter(_unescape(post["title"]["rendered"]))
            if not base or base in seen:
                continue
            seen.add(base)
            results.append(SearchResult(title=base, url=self.absolute_url(post["link"])))
        return results

    def search(self, query: str) -> List[SearchResult]:
        posts = self._api(
            "/posts", search=(query or "").strip(), per_page=100, _fields=_POST_FIELDS
        )
        return self._dedupe(posts)[:10]

    # -- novel details ------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        slug = self._slug_from_url(novel.url)
        post = self._post(slug)
        title = _unescape(post["title"]["rendered"])
        siblings = self._series(post) or [post]

        novel.title = _strip_chapter(title) or title
        novel.status = NovelStatus.ongoing.value
        novel.tags = self._terms(post)
        novel.genres = list(novel.tags)

        page = self.scraper.get_soup(novel.url)
        author = page.select_one(".author, .byline a, [rel=author]")
        if author:
            name = author.get_text(" ", strip=True)
            # "admin" is the WordPress account of the site, not a writer
            if name and name.lower() != "admin":
                novel.author = name

        for index, item in enumerate(siblings, start=1):
            chapter_title = _unescape(item["title"]["rendered"]) or f"Chapter {index}"
            novel.add_chapter(
                title=chapter_title,
                url=self.absolute_url(item["link"]),
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        slug = self._slug_from_url(chapter.url)
        posts = self._api("/posts", slug=slug, per_page=1, _fields="content")
        if not posts:
            chapter.body = ""
            return
        raw = (posts[0].get("content") or {}).get("rendered") or ""
        if not raw:
            chapter.body = ""
            return
        soup = self.scraper.make_soup(raw)
        chapter.body = self.cleaner.extract_contents(soup.body or soup)
