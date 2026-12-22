from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Optional
from urllib.parse import quote, unquote, urlparse

from bs4 import BeautifulSoup

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOST = "trialntried.wordpress.com"
_HOME = "https://trialntried.wordpress.com/"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_SCAN_FIELDS = "ID,title,URL,slug,date,categories,type,content"
_PAGE_FIELDS = "ID,title,URL,slug,content,featured_image,type"
_CAT_FIELDS = "ID,name,slug,post_count,description"
_MAX_PAGES = 10
_MIN_CATALOG = 3
# A real chapter here is hundreds of words; off-site stubs are ~15 words.
_MIN_WORDS = 120

_NON_NOVEL_CAT_RE = re.compile(r"^(?:uncategorized|announcements?)$", re.IGNORECASE)
_BAD_COVER_RE = re.compile(
    r"qi-bin-w4hbafegiac-unsplash|placeholder|logo|icon|avatar|gravatar|blavatar|site-icon",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)
_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _squash_html_text(text: str) -> str:
    return " ".join(unescape(text or "").split())


def _wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "lxml")


def _norm(text: str) -> str:
    text = _squash_html_text(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _slug_key(slug: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (slug or "").lower())


def _url_path_slug(url: str) -> str:
    return unquote(urlparse(url or "").path).rstrip("/").rsplit("/", 1)[-1]


def _word_count(html: str) -> int:
    return len(re.sub(r"<[^>]+>", " ", unescape(html or "")).split())


def _img_url(src: str) -> Optional[str]:
    clean = unescape((src or "").strip()).split("?")[0]
    if not clean:
        return None
    if _BAD_COVER_RE.search(clean):
        return None
    sm = _SIZE_RE.search(clean)
    if sm:
        w, h = int(sm.group(1)), int(sm.group(2))
        if w <= 200 and h <= 200:
            return None
    if re.search(r"\.(?:jpe?g|png|webp|gif)$", clean, re.IGNORECASE):
        return _wp_photon_url(clean)
    return None


def _is_password(post: dict[str, Any]) -> bool:
    content = str(post.get("content") or "")
    return bool(post.get("password")) or "post-password-form" in content


def _is_stub(post: dict[str, Any]) -> bool:
    """An off-site chapter pointer: no real on-site chapter text."""
    if _is_password(post):
        return False
    return _word_count(str(post.get("content") or "")) < _MIN_WORDS


def _title_of(item: dict[str, Any]) -> str:
    return _squash_html_text(str(item.get("title") or ""))


def _slugs_related(page_slug: str, cat_slug: str) -> bool:
    a = _slug_key(page_slug)
    b = _slug_key(cat_slug)
    if not a or not b:
        return False
    if a == b:
        return True
    if a in b or b in a:
        return abs(len(a) - len(b)) <= 4
    # Small edit distance (handles dudu-diary vs dudus-diary).
    if abs(len(a) - len(b)) <= 2:
        short, long_ = (a, b) if len(a) <= len(b) else (b, a)
        if len(short) == len(long_):
            diffs = sum(1 for x, y in zip(short, long_, strict=False) if x != y)
            if diffs <= 1 and len(short) >= 6:
                return True
        else:
            for i in range(len(long_)):
                if long_[:i] + long_[i + 1 :] == short and len(short) >= 6:
                    return True
    prefix = 0
    for x, y in zip(a, b, strict=False):
        if x == y:
            prefix += 1
        else:
            break
    return prefix >= min(len(a), len(b)) - 2 and prefix >= 6


class TrialNTriedCrawler(CrawlerTemplate):
    base_url = ["https://trialntried.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: Optional[list[dict[str, Any]]] = None
        self._categories_cache: Optional[list[dict[str, Any]]] = None
        self._pages_cache: Optional[list[dict[str, Any]]] = None
        self._dropped_slugs_cache: Optional[set[str]] = None
        self._bodies: dict[str, str] = {}

    # -- API ------------------------------------------------------------- #

    def _get_json_api(self, path: str) -> Any:
        return self.scraper.get_json(_API + path)

    def _fetch_categories(self) -> list[dict[str, Any]]:
        if self._categories_cache is None:
            data = self._get_json_api(f"/categories/?number=100&fields={_CAT_FIELDS}")
            cats = data.get("categories") if isinstance(data, dict) else None
            self._categories_cache = [c for c in (cats or []) if isinstance(c, dict)]
        return self._categories_cache

    def _fetch_pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is None:
            data = self._get_json_api(
                f"/posts/?type=page&number=100&order=ASC&fields={_PAGE_FIELDS}"
            )
            pages = data.get("posts") if isinstance(data, dict) else None
            self._pages_cache = [p for p in (pages or []) if isinstance(p, dict)]
        return self._pages_cache

    def _fetch_page_by_slug(self, slug: str) -> Optional[dict[str, Any]]:
        for page in self._pages_cache or []:
            if str(page.get("slug") or "").lower() == slug.lower():
                return page
        data = self._get_json_api(
            f"/posts/slug:{quote(slug, safe='')}?type=page&fields={_PAGE_FIELDS}"
        )
        if isinstance(data, dict) and data.get("ID"):
            return data
        return None

    def _fetch_all_posts(self) -> list[dict[str, Any]]:
        """All posts with content (catalog build only)."""
        posts: list[dict[str, Any]] = []
        for page_no in range(1, _MAX_PAGES + 1):
            data = self._get_json_api(
                f"/posts/?number=100&page={page_no}&order=ASC&fields={_SCAN_FIELDS}"
            )
            batch = data.get("posts") if isinstance(data, dict) else None
            if not batch:
                if page_no == 1:
                    raise LNException(f"No posts returned by {_HOME}")
                break
            got = 0
            seen_ids = {p.get("ID") for p in posts}
            for item in batch:
                if not isinstance(item, dict):
                    continue
                pid = item.get("ID")
                if pid in seen_ids:
                    continue
                posts.append(item)
                got += 1
            found = int((data or {}).get("found") or 0)
            if got == 0 or len(posts) >= found or len(batch) < 100:
                break
        else:
            raise LNException(
                f"Post listing hit the cap ({len(posts)} posts); catalog may be incomplete"
            )
        return posts

    def _fetch_category_posts(self, cat_slug: str) -> list[dict[str, Any]]:
        """All posts in one category, oldest first."""
        posts: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        for page_no in range(1, _MAX_PAGES + 1):
            data = self._get_json_api(
                "/posts/?category="
                + quote(cat_slug, safe="")
                + f"&number=100&page={page_no}&order=ASC&fields={_SCAN_FIELDS}"
            )
            batch = data.get("posts") if isinstance(data, dict) else None
            if not batch:
                if page_no == 1:
                    return []
                break
            got = 0
            for item in batch:
                if not isinstance(item, dict):
                    continue
                pid = item.get("ID")
                if pid in seen_ids:
                    continue
                seen_ids.add(pid)
                posts.append(item)
                got += 1
            found = int((data or {}).get("found") or 0)
            if got == 0 or len(posts) >= found or len(batch) < 100:
                break
        else:
            raise LNException(f"Category {cat_slug!r} hit the post cap ({len(posts)} posts)")
        return posts

    # -- classification -------------------------------------------------- #

    @staticmethod
    def _is_novel_category(cat: dict[str, Any]) -> bool:
        slug = str(cat.get("slug") or "").strip().lower()
        name = str(cat.get("name") or "").strip()
        if not slug or not name:
            return False
        if _NON_NOVEL_CAT_RE.match(slug):
            return False
        return int(cat.get("post_count") or 0) > 0

    @staticmethod
    def _post_category_slugs(post: dict[str, Any]) -> list[str]:
        cats = post.get("categories")
        if isinstance(cats, dict):
            return [
                str(c.get("slug") or "").lower()
                for c in cats.values()
                if isinstance(c, dict) and c.get("slug")
            ]
        if isinstance(cats, list):
            return [
                str(c.get("slug") or "").lower()
                for c in cats
                if isinstance(c, dict) and c.get("slug")
            ]
        return []

    def _full_posts_for_category(
        self, posts: list[dict[str, Any]], cat_slug: str
    ) -> list[dict[str, Any]]:
        want = cat_slug.lower()
        out: list[dict[str, Any]] = []
        for post in posts:
            if want not in self._post_category_slugs(post):
                continue
            if _is_stub(post) or _is_password(post):
                continue
            out.append(post)
        return out

    def _category_by_slug(self, slug: str) -> Optional[dict[str, Any]]:
        want = slug.lower()
        for cat in self._fetch_categories():
            if str(cat.get("slug") or "").lower() == want:
                return cat
        return None

    def _index_page_for_category(self, cat: dict[str, Any]) -> Optional[dict[str, Any]]:
        cat_slug = str(cat.get("slug") or "").lower()
        cat_name = _norm(str(cat.get("name") or ""))
        pages = self._fetch_pages()
        # Exact slug match.
        for page in pages:
            if str(page.get("slug") or "").lower() == cat_slug:
                return page
        # Normalized slug / title match.
        best: Optional[dict[str, Any]] = None
        best_score = -1
        for page in pages:
            pslug = str(page.get("slug") or "").lower()
            ptitle = _norm(str(page.get("title") or ""))
            score = -1
            if pslug and _slugs_related(pslug, cat_slug):
                score = 2
            if (
                ptitle
                and cat_name
                and (ptitle == cat_name or cat_name in ptitle or ptitle in cat_name)
            ):
                score = max(score, 3)
            if score > best_score:
                best_score = score
                best = page
        return best if best_score >= 2 else None

    def _dropped_category_slugs(self) -> set[str]:
        if self._dropped_slugs_cache is None:
            slugs: set[str] = set()
            page = self._fetch_page_by_slug("dropped")
            if page:
                content = str(page.get("content") or "")
                for m in re.findall(r"\bcategory-([a-z0-9-]+)\b", content):
                    slugs.add(m.lower())
            self._dropped_slugs_cache = slugs
        return self._dropped_slugs_cache

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        cats = self._fetch_categories()
        posts = self._fetch_all_posts()
        self._fetch_pages()
        novels: list[dict[str, Any]] = []
        for cat in cats:
            if not self._is_novel_category(cat):
                continue
            cat_slug = str(cat.get("slug") or "").lower()
            full = self._full_posts_for_category(posts, cat_slug)
            if not full:
                continue
            page = self._index_page_for_category(cat)
            title = _title_of(page) if page else _squash_html_text(str(cat.get("name") or ""))
            novels.append(
                {
                    "title": title,
                    "slug": cat_slug,
                    "url": f"{_HOME}category/{cat_slug}/",
                    "page_slug": str(page.get("slug") or "") if page else "",
                    "chapters": len(full),
                }
            )
        novels.sort(key=lambda r: str(r["title"]).casefold())
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels on {_HOME}")
        return novels

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _catalog_results(self) -> list[SearchResult]:
        return [
            SearchResult(
                title=str(r["title"]),
                url=str(r["url"]),
                info=f"{r['chapters']} chapters",
            )
            for r in self._catalog()
        ]

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.casefold().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog_results() if all(t in r.title.casefold() for t in terms)][
            :50
        ]

    # -- novel ----------------------------------------------------------- #

    def _resolve_category(self, url: str) -> dict[str, Any]:
        path = unquote(urlparse(url or "").path).strip("/")
        cats = [c for c in self._fetch_categories() if self._is_novel_category(c)]

        m = re.match(r"^category/([^/]+)", path)
        if m:
            wanted = m.group(1).lower()
            for cat in cats:
                if str(cat.get("slug") or "").lower() == wanted:
                    return cat
            raise LNException(f"No novel category for {url}")

        slug = path.rsplit("/", 1)[-1] if path else ""
        if not slug:
            raise LNException(f"No novel in URL: {url}")

        # Direct slug match.
        for cat in cats:
            if str(cat.get("slug") or "").lower() == slug.lower():
                return cat

        # Normalized slug match (handles small slug variants like *-crush-2).
        for cat in cats:
            cat_slug = str(cat.get("slug") or "").lower()
            if _slugs_related(slug, cat_slug):
                return cat

        # Title match via the index page (handles dudu-diary vs dudus-diary).
        page = self._fetch_page_by_slug(slug)
        if page:
            ptitle = _norm(str(page.get("title") or ""))
            for cat in cats:
                cat_name = _norm(str(cat.get("name") or ""))
                if (
                    ptitle
                    and cat_name
                    and (ptitle == cat_name or cat_name in ptitle or ptitle in cat_name)
                ):
                    return cat
            content = str(page.get("content") or "")
            found: list[str] = []
            for m2 in re.findall(r"\bcategory-([a-z0-9-]+)\b", content):
                if any(str(c.get("slug") or "").lower() == m2.lower() for c in cats):
                    found.append(m2.lower())
            for cand in list(dict.fromkeys(found)):
                if _slugs_related(slug, cand):
                    matched = self._category_by_slug(cand)
                    if matched is not None and self._is_novel_category(matched):
                        return matched

        raise LNException(f"No novel category for {url}")

    def _extract_synopsis(self, content: str) -> str:
        if not content:
            return ""
        soup = _make_soup(content)
        cover = soup.select_one(".wp-block-cover__inner-container")
        if cover:
            parts = [_squash_html_text(p.get_text(" ", strip=True)) for p in cover.find_all("p")]
            parts = [p for p in parts if p]
            if parts:
                return "\n\n".join(parts)
        # Fallback: paragraphs before the post-listing block.
        out: list[str] = []
        for el in soup.find_all(["p", "li"]):
            if el.find_parent(
                class_=lambda c: (
                    isinstance(c, str) and "wp-block-newspack-blocks-homepage-articles" in c
                )
            ):
                continue
            parent_classes = " ".join(el.parent.get("class") or []) if el.parent else ""
            if "wp-block-newspack-blocks-homepage-articles" in parent_classes:
                continue
            text = _squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            out.append(text)
            if sum(len(x) for x in out) > 4000:
                break
        return "\n\n".join(out).strip()[:4000]

    def _extract_cover(self, content: str) -> Optional[str]:
        if not content:
            return None
        soup = _make_soup(content)
        for img in soup.find_all("img"):
            src = str(img.get("data-src") or img.get("src") or "")
            url = _img_url(src)
            if url:
                return url
        return None

    def _status_for_category(self, cat_slug: str) -> str:
        if cat_slug.lower() in self._dropped_category_slugs():
            return "Cancelled"
        return "Unknown"

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        cat = self._resolve_category(novel.url)
        cat_slug = str(cat.get("slug") or "").lower()
        cat_name = _squash_html_text(str(cat.get("name") or ""))

        posts = self._fetch_category_posts(cat_slug)
        if not posts:
            raise LNException(f"No posts for {novel.url}")

        # Resolve index page for metadata.
        page = self._index_page_for_category(cat)
        if not page:
            # Try a direct fetch by category slug as a fallback.
            page = self._fetch_page_by_slug(cat_slug)

        novel.title = (_title_of(page) if page else "") or cat_name
        novel.language = self.language
        page_content = str((page or {}).get("content") or "")

        synopsis = self._extract_synopsis(page_content)
        if synopsis:
            novel.synopsis = synopsis

        cover = self._extract_cover(page_content)
        if cover:
            novel.cover_url = cover

        novel.status = self._status_for_category(cat_slug)

        self._bodies = {}
        seen: set[str] = set()
        locked = 0
        stubs = 0
        for post in posts:
            url = str(post.get("URL") or "").strip()
            if not url or url in seen:
                continue
            seen.add(url)
            if _is_stub(post):
                stubs += 1
                continue
            if _is_password(post):
                locked += 1
                logger.info("Skipped locked chapter: %s", url)
                continue
            title = _title_of(post)
            self._bodies[url] = str(post.get("content") or "").strip()
            novel.chapters.append(
                Chapter(id=len(novel.chapters) + 1, url=url, title=title, volume=1)
            )

        if stubs:
            logger.info(
                "Skipped %d stub/off-site chapter(s) of %s",
                stubs,
                novel.url,
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        if not novel.chapters:
            raise LNException(f"No readable chapter posts for {novel.url}")

        novel.volumes = [Volume(id=1)]

    def download_chapter(self, chapter: Chapter) -> None:
        html = getattr(self, "_bodies", {}).pop(chapter.url, "")
        if not html:
            slug = _url_path_slug(chapter.url or "")
            if not slug:
                raise LNException(f"No chapter slug in URL: {chapter.url}")
            data = self._get_json_api(
                f"/posts/slug:{quote(slug, safe='')}?fields=ID,title,URL,content,password"
            )
            if not isinstance(data, dict) or not data.get("ID"):
                raise LNException(f"Chapter not found: {chapter.url}")
            if _is_password(data):
                raise LNException(f"Password-protected chapter: {chapter.url}")
            html = str(data.get("content") or "")

        if _is_password({"content": html}):
            raise LNException(f"Password-protected chapter: {chapter.url}")

        soup = _make_soup(html)
        chapter.body = self.cleaner.extract_contents(soup.body or soup)
