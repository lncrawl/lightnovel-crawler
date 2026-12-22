"""Moonlax Novel (moonlaxnovel.wordpress.com) - English fan translations hosted
on WordPress.com.

The blog host is 403-blocked by a JS hashcash challenge, so all reads go
through the public WordPress.com REST API
(``public-api.wordpress.com/rest/v1.1/sites/moonlaxnovel.wordpress.com/``).

Novels are WordPress categories and chapters are the category's posts, read in
ascending date order. Chapter bodies are the post HTML (WP block paragraphs)
with the on-site "TOC / Prev / Next" navigation stripped.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOST = "moonlaxnovel.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_POST_FIELDS = "ID,title,URL,slug,date,categories,type,content,password,has_password"
_CAT_FIELDS = "ID,name,slug,post_count,description,parent"
_MAX_CAT_PAGES = 5
_MAX_POST_PAGES = 20
_MIN_CATALOG = 5

# Generic WordPress/site buckets that are not novels.
_NON_NOVEL_CAT_RE = re.compile(
    r"^(?:uncategorized|announcement|announcements|news|blog)$",
    re.IGNORECASE,
)


def _squash(text: Optional[str]) -> str:
    return " ".join(unescape(text or "").split())


def _norm_url(url: str) -> str:
    """Normalize a URL for dedupe (case-insensitive, percent-decoded path)."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
    except ValueError:
        return raw.casefold()
    scheme = (parsed.scheme or "https").lower()
    host = (parsed.hostname or "").lower()
    path = unquote(parsed.path).lower().rstrip("/")
    query = parsed.query
    if query:
        params = sorted(parse_qsl(query, keep_blank_values=True))
        query = urlencode(params)
        return f"{scheme}://{host}{path}?{query}"
    return f"{scheme}://{host}{path}"


def _url_path_slug(url: str) -> str:
    path = unquote(urlparse(url or "").path).strip("/")
    if not path:
        return ""
    return path.rsplit("/", 1)[-1]


def _is_password(post: Dict[str, Any]) -> bool:
    if post.get("has_password"):
        return True
    return bool(post.get("password"))


def _is_locked_body(content: str) -> bool:
    lower = (content or "").lower()
    return "post-password-form" in lower or "protected-post-form" in lower


def _strip_nav_blocks(body: Any) -> None:
    """Remove on-site TOC / Prev / Next navigation paragraphs."""
    for el in list(body.find_all(["p", "div"])):
        text = " ".join(el.get_text(" ", strip=True).split())
        if not text or len(text) > 120:
            continue
        lower = text.casefold()
        keywords = re.findall(r"\b(?:prev(?:ious)?|next|toc|table\s+of\s+contents)\b", lower)
        if not keywords:
            continue
        remainder = re.sub(
            r"\b(?:prev(?:ious)?|next|toc|table\s+of\s+contents)\b",
            "",
            lower,
        )
        remainder = re.sub(r"[\s|/·•\-–—:]+", "", remainder)
        # A lone "i" is used as a separator ("TOC I Next").
        remainder = re.sub(r"\bi\b", "", remainder).strip()
        if remainder:
            continue
        # Require at least two nav tokens, or one token plus a link, to avoid
        # stripping a lone "Next" that happens to be real content.
        if len(keywords) >= 2 or el.find("a"):
            el.decompose()


def _strip_junk(body: Any) -> None:
    for junk in body.select(
        ".sharedaddy, .jp-relatedposts, .wpcnt, #jp-post-flair, "
        ".wp-block-buttons, .wp-block-jetpack-subscriptions, "
        ".wp-block-jetpack-likes, .wp-block-post-navigation-link"
    ):
        junk.decompose()


class MoonlaxNovelCrawler(CrawlerTemplate):
    base_url = ["https://moonlaxnovel.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: Optional[List[Dict[str, Any]]] = None
        self._categories_cache: Optional[List[Dict[str, Any]]] = None
        self._bodies: Dict[str, str] = {}
        self._post_ids: Dict[str, int] = {}

    # -- API ------------------------------------------------------------- #

    def _get_json_api(self, path: str) -> Any:
        return self.scraper.get_json(_API + path)

    def _fetch_categories(self) -> List[Dict[str, Any]]:
        if self._categories_cache is not None:
            return self._categories_cache

        cats: List[Dict[str, Any]] = []
        seen: set = set()
        expected: Optional[int] = None
        for page_no in range(1, _MAX_CAT_PAGES + 1):
            data = self._get_json_api(
                f"/categories/?number=100&page={page_no}&fields={_CAT_FIELDS}"
            )
            if not isinstance(data, dict):
                if page_no == 1:
                    raise LNException(f"No category data from {self.scraper.origin}")
                break
            batch = data.get("categories")
            found = int(data.get("found") or 0)
            if expected is None and found:
                expected = found
            if not isinstance(batch, list) or not batch:
                if page_no == 1:
                    raise LNException(f"No categories returned by {self.scraper.origin}")
                break
            got = 0
            for item in batch:
                if not isinstance(item, dict):
                    continue
                cid = item.get("ID")
                key = cid if isinstance(cid, int) else str(item.get("slug") or "")
                if not key or key in seen:
                    continue
                seen.add(key)
                cats.append(item)
                got += 1
            if got == 0:
                raise LNException(
                    f"Category page {page_no} made no progress on {self.scraper.origin}"
                )
            if expected and len(cats) >= expected:
                break
            if page_no >= _MAX_CAT_PAGES and expected and len(cats) < expected:
                raise LNException(
                    f"Category cap reached before total on {self.scraper.origin}: "
                    f"{len(cats)}/{expected}"
                )

        if not cats:
            raise LNException(f"No categories returned by {self.scraper.origin}")
        if expected and len(cats) < expected:
            raise LNException(
                f"Partial category list on {self.scraper.origin}: {len(cats)}/{expected}"
            )
        self._categories_cache = cats
        return self._categories_cache

    def _is_novel_category(self, cat: Dict[str, Any]) -> bool:
        slug = str(cat.get("slug") or "").strip().lower()
        name = _squash(str(cat.get("name") or ""))
        count = int(cat.get("post_count") or 0)
        if not slug or not name or count <= 0:
            return False
        return not _NON_NOVEL_CAT_RE.match(slug)

    def _fetch_novel_categories(self) -> List[Dict[str, Any]]:
        return [c for c in self._fetch_categories() if self._is_novel_category(c)]

    def _category_by_slug(self, slug: str) -> Optional[Dict[str, Any]]:
        want = (slug or "").strip().lower()
        if not want:
            return None
        for cat in self._fetch_categories():
            if str(cat.get("slug") or "").strip().lower() == want:
                return cat
        return None

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> List[Dict[str, Any]]:
        novels: List[Dict[str, Any]] = []
        for cat in self._fetch_novel_categories():
            slug = str(cat.get("slug") or "").strip().lower()
            title = _squash(str(cat.get("name") or ""))
            count = int(cat.get("post_count") or 0)
            if not slug or not title or count <= 0:
                continue
            novels.append(
                {
                    "title": title,
                    "slug": slug,
                    "url": f"{self.scraper.origin}category/{slug}/",
                    "chapters": count,
                }
            )
        novels.sort(key=lambda r: str(r["title"]).casefold())
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels on {self.scraper.origin}")
        return novels

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _catalog_results(self) -> List[SearchResult]:
        return [
            SearchResult(
                title=str(item.get("title") or ""),
                url=str(item.get("url") or ""),
                info=f"{int(item.get('chapters') or 0)} chapters",
            )
            for item in self._catalog()
        ]

    def search(self, query: str) -> List[SearchResult]:
        q = _squash(query).casefold()
        if not q:
            return []
        terms = [t for t in q.split() if t]
        if not terms:
            return []
        results: List[SearchResult] = []
        for item in self._catalog_results():
            hay = item.title.casefold()
            if all(t in hay for t in terms):
                results.append(item)
        return results[:50]

    # -- novel ----------------------------------------------------------- #

    def _category_slug_from_url(self, url: str) -> Optional[str]:
        path = unquote(urlparse(url or "").path).strip("/")
        match = re.match(r"^category/([^/]+)", path, re.IGNORECASE)
        if match:
            return match.group(1).lower()
        return None

    def _category_slug_for_post_slug(self, post_slug: str) -> str:
        data = self._get_json_api(
            f"/posts/slug:{quote(post_slug, safe='')}"
            "?fields=ID,slug,categories,type,has_password,password"
        )
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Post not found for slug '{post_slug}' on {self.scraper.origin}")
        cats = data.get("categories")
        if isinstance(cats, dict):
            cat_slugs = [str(k).strip().lower() for k in cats if str(k).strip()]
            for slug in cat_slugs:
                cat = self._category_by_slug(slug)
                if cat and self._is_novel_category(cat):
                    return slug
            for slug in cat_slugs:
                if not _NON_NOVEL_CAT_RE.match(slug):
                    return slug
        raise LNException(
            f"No novel category found for post '{post_slug}' on {self.scraper.origin}"
        )

    def _resolve_category_slug(self, url: str) -> str:
        slug = self._category_slug_from_url(url)
        if slug:
            return slug

        path = unquote(urlparse(url or "").path).strip("/")
        match = re.match(r"^\d{4}/\d{2}/\d{2}/([^/]+)", path)
        if match:
            return self._category_slug_for_post_slug(match.group(1).lower())

        last = path.rsplit("/", 1)[-1].lower() if path else ""
        if last:
            cat = self._category_by_slug(last)
            if cat and self._is_novel_category(cat):
                return last

        raise LNException(f"Could not resolve novel category from {url}")

    def _fetch_posts_for_category(self, cat_slug: str) -> List[Dict[str, Any]]:
        posts: List[Dict[str, Any]] = []
        seen_ids: set = set()
        expected: Optional[int] = None
        for page_no in range(1, _MAX_POST_PAGES + 1):
            data = self._get_json_api(
                f"/posts/?category={quote(cat_slug, safe='')}"
                f"&number=100&page={page_no}&order=ASC&fields={_POST_FIELDS}"
            )
            if not isinstance(data, dict):
                if page_no == 1:
                    raise LNException(
                        f"No post data for category '{cat_slug}' on {self.scraper.origin}"
                    )
                break
            batch = data.get("posts")
            found = int(data.get("found") or 0)
            if expected is None and found:
                expected = found
            if not isinstance(batch, list) or not batch:
                if page_no == 1:
                    raise LNException(
                        f"No posts returned for category '{cat_slug}' on {self.scraper.origin}"
                    )
                break
            got = 0
            for item in batch:
                if not isinstance(item, dict):
                    continue
                pid = item.get("ID")
                key = pid if isinstance(pid, int) else str(item.get("slug") or "")
                if not key or key in seen_ids:
                    continue
                seen_ids.add(key)
                posts.append(item)
                got += 1
            if got == 0:
                raise LNException(
                    f"Post page {page_no} made no progress for '{cat_slug}' "
                    f"on {self.scraper.origin}"
                )
            if expected and len(posts) >= expected:
                break
            if page_no >= _MAX_POST_PAGES and expected and len(posts) < expected:
                raise LNException(
                    f"Post page cap reached before total for '{cat_slug}': {len(posts)}/{expected}"
                )

        if not posts:
            raise LNException(f"No posts found for category '{cat_slug}' on {self.scraper.origin}")
        if expected and len(posts) < expected:
            raise LNException(f"Partial post list for '{cat_slug}': got {len(posts)}/{expected}")
        return posts

    def read_novel(self, novel: Novel) -> None:
        cat_slug = self._resolve_category_slug(novel.url)
        cat = self._category_by_slug(cat_slug)
        if not cat or not self._is_novel_category(cat):
            raise LNException(f"No novel category for {novel.url}")

        novel.title = _squash(str(cat.get("name") or "")) or cat_slug
        novel.url = f"{self.scraper.origin}category/{cat_slug}/"
        novel.status = NovelStatus.unknown.value

        posts = self._fetch_posts_for_category(cat_slug)
        if not posts:
            raise LNException(f"No chapter posts for {novel.url}")

        self._bodies = {}
        self._post_ids = {}
        seen_urls: set = set()
        locked = 0
        for post in posts:
            url = str(post.get("URL") or "").strip()
            if not url:
                continue
            norm = _norm_url(url)
            if not norm or norm in seen_urls:
                continue
            seen_urls.add(norm)

            if _is_password(post):
                locked += 1
                logger.info("Skipped locked chapter: %s", url)
                continue

            content = str(post.get("content") or "")
            if _is_locked_body(content):
                locked += 1
                logger.info("Skipped locked chapter (body): %s", url)
                continue

            title = _squash(str(post.get("title") or ""))
            pid = post.get("ID")
            if isinstance(pid, int):
                self._post_ids[url] = pid
            self._bodies[url] = content
            novel.add_chapter(id=len(novel.chapters) + 1, url=url, title=title, volume=1)

        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        if not novel.chapters:
            raise LNException(f"No readable chapter posts for {novel.url}")

        novel.add_volume(id=1, title=novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        html = self._bodies.pop(chapter.url, "")
        pid = self._post_ids.pop(chapter.url, None)
        if not html:
            if isinstance(pid, int):
                data = self._get_json_api(
                    f"/posts/{pid}?fields=ID,title,URL,content,password,has_password,type"
                )
            else:
                slug = _url_path_slug(chapter.url or "")
                if not slug:
                    raise LNException(f"No chapter slug in URL: {chapter.url}")
                data = self._get_json_api(
                    f"/posts/slug:{quote(slug, safe='')}"
                    "?fields=ID,title,URL,content,password,has_password,type"
                )
            if not isinstance(data, dict) or not data.get("ID"):
                raise LNException(f"Chapter not found: {chapter.url}")
            if _is_password(data):
                raise LNException(f"Password-protected chapter: {chapter.url}")
            html = str(data.get("content") or "")

        if _is_locked_body(html):
            raise LNException(f"Password-protected chapter: {chapter.url}")

        soup = self.scraper.make_soup(html)
        body = soup.body or soup
        _strip_nav_blocks(body)
        _strip_junk(body)
        chapter.body = self.cleaner.extract_contents(body)
