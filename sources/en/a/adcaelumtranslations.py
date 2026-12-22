"""Ad Caelum Translations (adcaelumtranslations.wordpress.com) — fan
translations of Japanese and Chinese web/light novels, read through the
public WordPress.com REST API (``public-api.wordpress.com/rest/v1.1``).
The blog host itself may answer the scraper with a browser check, so all
traffic goes to the public API and the blog host is never fetched.

Novels are WordPress post categories and chapters their posts, oldest
first. Index pages (WordPress pages) carry the synopsis, author, cover and
status; the "Dropped" / "Completed" page parents mark the translation
status. The generic "Translations" bucket, announcements and uncategorized
posts are not novels. Chapters that exist only as off-site links or as
unpublished TOC entries are never fabricated.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Set
from urllib.parse import quote, unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOST = "adcaelumtranslations.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_SCAN_FIELDS = "ID,title,URL,slug,date,categories,type,content"
_PAGE_FIELDS = "ID,title,URL,slug,content,featured_image,type,parent"
_CAT_FIELDS = "ID,name,slug,post_count,description"
_MAX_PAGES = 10
# Part of the catalog cache key: bump it when the catalog shape changes.
_CATALOG_VERSION = 1
_MIN_CATALOG = 5
_MIN_CHAPTERS = 2
# A real chapter here is hundreds of words; anything much shorter is not one.
_MIN_WORDS = 200

_NON_NOVEL_CAT_RE = re.compile(
    r"^(?:uncategorized|annoucements?|announcements?|translations)$", re.IGNORECASE
)
_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")
_BAD_COVER_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|cropped-|"
    r"kofi|ko-fi|buymeacoffee|buy-me-a-coffee|paypalobjects|donat(?:e|ion)|"
    r"support-button|become-a-patron",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)

_SYN_START_RE = re.compile(r"^(?:synopsis|description|summary)\s*[:：]?\s*(.*)$", re.IGNORECASE)
_SYN_STOP_RE = re.compile(
    r"^(?:available\s+here|raws?\s*(?:available)?\s*:|source\s*:|shortcuts?\s*:|"
    r"fan\s+discord\s*:|official\s+english\s+translation|previous\s+fan[\s-]*translated|"
    r"link\s+to\s+fan\s+mtl|this\s+(?:wn|ln|novel|translation|series)\b.*\b(?:dropped|licensed)\b|"
    r"chapters?\s+\d+[-\u2013\u2014]\d+\s+(?:were|was)\s+previously|"
    r"schedule\s*:|note\s*:|translations?\s+will\s+be|"
    r"(?:volume|arc|book|season)\s+\d+\b|table\s+of\s+contents|toc\b)\s*[:：]?",
    re.IGNORECASE,
)
_META_LINE_RE = re.compile(
    r"^(?:title|author|illustrator|genre|tags?|status|source|raws?|schedule|note|"
    r"associated\s+names?|alternative\s+names?|release\s+schedule|chapters?\s*:|"
    r"official\s+english\s+translation|previous\s+fan[\s-]*translated|"
    r"link\s+to\s+fan\s+mtl|fan\s+discord|available\s+here|shortcuts?|"
    r"chapters?\s+\d+[-\u2013\u2014]\d+\s+(?:were|was)\s+previously|"
    r"translations?\s+will\s+be)\s*[:：]",
    re.IGNORECASE,
)
_TITLE_LINE_RE = re.compile(r"^title\s*[:：]\s*(.+)$", re.IGNORECASE)
_AUTHOR_LINE_RE = re.compile(r"^author\s*[:：]\s*(.+)$", re.IGNORECASE)
_GENRE_LINE_RE = re.compile(r"^(?:genre|tags?)\s*[:：]\s*(.+)$", re.IGNORECASE)
_VOL_MARKER_RE = re.compile(r"^(?:volume|arc|book|season)\b", re.IGNORECASE)
_NAV_TEXTS = {
    "previous part",
    "next part",
    "table of contents",
    "previous chapter",
    "next chapter",
    "previous",
    "next",
    "",
}


def _clean(text: str) -> str:
    return " ".join(unescape(text or "").split())


def _norm(text: str) -> str:
    text = _clean(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = re.sub(r"[‐‑‒–—―\-]+", " ", text)
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _slug_key(slug: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (slug or "").lower())


def _url_path_slug(url: str) -> str:
    return unquote(urlparse(url or "").path).rstrip("/").rsplit("/", 1)[-1]


def _word_count(html: str) -> int:
    return len(re.sub(r"<[^>]+>", " ", unescape(html or "")).split())


def _lines(html: str) -> List[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|ul|ol|tr|blockquote)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    out: List[str] = []
    for raw in unescape(text).split("\n"):
        line = " ".join(raw.split())
        if line:
            out.append(line)
    return out


def _photon(url: str) -> str:
    """WordPress.com uploads may 403 on the blog host; Photon serves the same file."""
    clean = unescape(url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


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
        return _photon(clean)
    return None


def _same_host(url: str, host: str) -> bool:
    try:
        p = urlparse(url or "")
    except ValueError:
        return False
    netloc = (p.hostname or "").lower()
    return netloc in {host, "www." + host}


def _is_password(post: Dict[str, Any]) -> bool:
    content = str(post.get("content") or "")
    return bool(post.get("password")) or "post-password-form" in content


def _is_stub(post: Dict[str, Any]) -> bool:
    """An off-site chapter pointer: no real on-site chapter text."""
    if _is_password(post):
        return False
    return _word_count(str(post.get("content") or "")) < _MIN_WORDS


def _title_of(item: Dict[str, Any]) -> str:
    return _clean(str(item.get("title") or ""))


def _slugs_related(page_slug: str, cat_slug: str) -> bool:
    a = _slug_key(page_slug)
    b = _slug_key(cat_slug)
    if not a or not b:
        return False
    if a == b:
        return True
    if a in b or b in a:
        return abs(len(a) - len(b)) <= 8
    if abs(len(a) - len(b)) <= 2:
        short, long_ = (a, b) if len(a) <= len(b) else (b, a)
        if len(short) == len(long_):
            diffs = sum(1 for x, y in zip(short, long_, strict=False) if x != y)
            if diffs <= 1 and len(short) >= 4:
                return True
        for i in range(len(long_)):
            if long_[:i] + long_[i + 1 :] == short and len(short) >= 4:
                return True
    prefix = 0
    for x, y in zip(a, b, strict=False):
        if x == y:
            prefix += 1
        else:
            break
    return prefix >= min(len(a), len(b)) - 2 and prefix >= 4


def _split_csv(value: str) -> List[str]:
    parts = re.split(r"\s*[,/;|]\s*", value.strip())
    out: List[str] = []
    for part in parts:
        item = _clean(part)
        if item and item.lower() not in {"n/a", "none", "unknown", "-"}:
            out.append(item)
    return out


def _clean_author(value: str) -> List[str]:
    text = _clean(value)
    # Remove site-link noise but keep name aliases.
    text = re.sub(r"\s*\([^)]*\bsite\b[^)]*\)\s*", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*;\s*[^;]*\bsite\b.*$", "", text, flags=re.IGNORECASE)
    text = _clean(text)
    if not text:
        text = _clean(value)
    # Split only on obvious separators; keep parenthesized aliases intact.
    parts = re.split(r"\s*[;/|]\s*", text)
    return [p.strip() for p in parts if p.strip()]


def _starts_with_non_latin(title: str) -> bool:
    for ch in title:
        if ch.isalpha():
            return not ch.isascii()
    return False


class AdCaelumTranslationsCrawler(CrawlerTemplate):
    base_url = ["https://adcaelumtranslations.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def initialize(self) -> None:
        self._catalog_data: Optional[List[Dict[str, Any]]] = None
        self._categories_cache: Optional[List[Dict[str, Any]]] = None
        self._pages_cache: Optional[List[Dict[str, Any]]] = None
        self._bodies: Dict[str, str] = {}

    # -- API ------------------------------------------------------------- #

    def _get_json_api(self, path: str) -> Any:
        return self.scraper.get_json(_API + path)

    def _fetch_categories(self) -> List[Dict[str, Any]]:
        if self._categories_cache is None:
            data = self._get_json_api(f"/categories/?number=100&fields={_CAT_FIELDS}")
            cats = data.get("categories") if isinstance(data, dict) else None
            self._categories_cache = [c for c in (cats or []) if isinstance(c, dict)]
        return self._categories_cache

    def _fetch_pages(self) -> List[Dict[str, Any]]:
        if self._pages_cache is None:
            data = self._get_json_api(
                f"/posts/?type=page&number=100&order=ASC&fields={_PAGE_FIELDS}"
            )
            pages = data.get("posts") if isinstance(data, dict) else None
            self._pages_cache = [p for p in (pages or []) if isinstance(p, dict)]
        return self._pages_cache

    def _fetch_page_by_slug(self, slug: str) -> Optional[Dict[str, Any]]:
        for page in self._pages_cache or []:
            if str(page.get("slug") or "").lower() == slug.lower():
                return page
        data = self._get_json_api(
            f"/posts/slug:{quote(slug, safe='')}?type=page&fields={_PAGE_FIELDS}"
        )
        if isinstance(data, dict) and data.get("ID"):
            return data
        return None

    def _fetch_all_posts(self) -> List[Dict[str, Any]]:
        """All posts with content (catalog build only)."""
        posts: List[Dict[str, Any]] = []
        for page_no in range(1, _MAX_PAGES + 1):
            data = self._get_json_api(
                f"/posts/?number=100&page={page_no}&order=ASC&fields={_SCAN_FIELDS}"
            )
            batch = data.get("posts") if isinstance(data, dict) else None
            if not batch:
                if page_no == 1:
                    raise LNException(f"No posts returned by {self._home}")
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

    def _fetch_category_posts(self, cat_slug: str) -> List[Dict[str, Any]]:
        """All posts in one category, oldest first."""
        posts: List[Dict[str, Any]] = []
        seen_ids: Set[Any] = set()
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
    def _is_novel_category(cat: Dict[str, Any]) -> bool:
        slug = str(cat.get("slug") or "").strip().lower()
        name = str(cat.get("name") or "").strip()
        if not slug or not name:
            return False
        if _NON_NOVEL_CAT_RE.match(slug):
            return False
        return int(cat.get("post_count") or 0) > 0

    @staticmethod
    def _post_category_slugs(post: Dict[str, Any]) -> List[str]:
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

    def _readable_posts_for_category(
        self, posts: List[Dict[str, Any]], cat_slug: str
    ) -> List[Dict[str, Any]]:
        want = cat_slug.lower()
        out: List[Dict[str, Any]] = []
        for post in posts:
            if want not in self._post_category_slugs(post):
                continue
            if _is_stub(post) or _is_password(post):
                continue
            out.append(post)
        return out

    def _category_by_slug(self, slug: str) -> Optional[Dict[str, Any]]:
        want = slug.lower()
        for cat in self._fetch_categories():
            if str(cat.get("slug") or "").lower() == want:
                return cat
        return None

    def _page_parent_slug(self, page: Dict[str, Any]) -> str:
        parent = page.get("parent")
        if not isinstance(parent, dict):
            return ""
        pid = parent.get("ID")
        if pid is not None:
            for p in self._fetch_pages():
                if p.get("ID") == pid:
                    return str(p.get("slug") or "").lower()
        title = str(parent.get("title") or "").strip().lower()
        return re.sub(r"[^a-z0-9-]+", "-", title).strip("-")

    def _index_page_for_category(self, cat: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        cat_slug = str(cat.get("slug") or "").lower()
        cat_name = _norm(str(cat.get("name") or ""))
        pages = self._fetch_pages()

        for page in pages:
            if str(page.get("slug") or "").lower() == cat_slug:
                return page

        best: Optional[Dict[str, Any]] = None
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

    # -- metadata extraction --------------------------------------------- #

    @staticmethod
    def _extract_cover(content: str) -> Optional[str]:
        if not content:
            return None
        # Prefer data-orig-file (full-size WP.com upload) when present.
        for m in re.finditer(r"<img\b[^>]*>", content, flags=re.IGNORECASE):
            tag = m.group(0)
            orig = re.search(
                r"""\bdata-orig-file\s*=\s*["']([^"']+)["']""", tag, flags=re.IGNORECASE
            )
            src_m = re.search(r"""\bsrc\s*=\s*["']([^"']+)["']""", tag, flags=re.IGNORECASE)
            candidate = orig.group(1) if orig else (src_m.group(1) if src_m else "")
            url = _img_url(candidate)
            if url:
                return url
        return None

    @staticmethod
    def _extract_synopsis(content: str) -> str:
        if not content:
            return ""
        blocks = re.findall(
            r"<(?:p|div|li|h[1-6])\b[^>]*>(.*?)</(?:p|div|li|h[1-6])>",
            content,
            flags=re.IGNORECASE | re.DOTALL,
        )
        for block in blocks:
            lines = _lines(block)
            for i, line in enumerate(lines):
                m = _SYN_START_RE.match(line)
                if not m:
                    continue
                collected: List[str] = []
                rest = m.group(1).strip()
                if rest and not _SYN_STOP_RE.match(rest) and not _META_LINE_RE.match(rest):
                    collected.append(rest)
                for nxt in lines[i + 1 :]:
                    if _SYN_STOP_RE.match(nxt) or _META_LINE_RE.match(nxt):
                        break
                    collected.append(nxt)
                result = "\n\n".join(collected).strip()
                if result:
                    return result[:4000]
        return ""

    @staticmethod
    def _extract_meta_field(content: str, rx: re.Pattern[str]) -> str:
        for line in _lines(content):
            m = rx.match(line)
            if m:
                return _clean(m.group(1))
        return ""

    @staticmethod
    def _toc_volume_map(content: str) -> Dict[str, str]:
        """Map chapter URL slug -> volume/arc marker title from the index TOC."""
        if not content:
            return {}
        vol_map: Dict[str, str] = {}
        current_vol = ""
        soup_c = re.compile(r"<[^>]+>")
        tag_re = re.compile(
            r"<(?P<close>/)?(?P<name>[a-zA-Z0-9]+)(?P<attrs>[^>]*)>",
            re.IGNORECASE,
        )
        for m in tag_re.finditer(content):
            name = m.group("name").lower()
            is_close = bool(m.group("close"))
            attrs = m.group("attrs") or ""

            if not is_close and name in {
                "strong",
                "b",
                "h1",
                "h2",
                "h3",
                "h4",
                "h5",
                "h6",
            }:
                close = re.search(rf"</{re.escape(name)}\s*>", content[m.end() :], re.IGNORECASE)
                if close:
                    inner = content[m.end() : m.end() + close.start()]
                    text = _clean(soup_c.sub(" ", inner))
                    if _VOL_MARKER_RE.match(text):
                        current_vol = text.strip()
                continue

            if not is_close and name == "a" and current_vol:
                href_m = re.search(r"""href\s*=\s*["']([^"']+)["']""", attrs, flags=re.IGNORECASE)
                if href_m:
                    href = unescape(href_m.group(1) or "").strip()
                    if _same_host(href, _HOST):
                        slug = _url_path_slug(href)
                        if slug:
                            vol_map[slug.lower()] = current_vol
        return vol_map

    @staticmethod
    def _toc_title_map(content: str) -> Dict[str, str]:
        """Map chapter URL slug -> TOC link text (preferred display title)."""
        if not content:
            return {}
        out: Dict[str, str] = {}
        for m in re.finditer(
            r"""<a\b[^>]*href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""",
            content,
            flags=re.IGNORECASE | re.DOTALL,
        ):
            href = unescape(m.group(1) or "").strip()
            if not _same_host(href, _HOST):
                continue
            label = _clean(re.sub(r"<[^>]+>", " ", m.group(2) or ""))
            if not label:
                continue
            # Skip bare "Part N" labels (incomplete split-chapter titles).
            if re.match(r"^(?:part|pt\.?)\s*\d+\s*$", label, re.IGNORECASE):
                continue
            slug = _url_path_slug(href).lower()
            if slug:
                out.setdefault(slug, label)
        return out

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> List[Dict[str, Any]]:
        cats = self._fetch_categories()
        posts = self._fetch_all_posts()
        self._fetch_pages()
        novels: List[Dict[str, Any]] = []
        for cat in cats:
            if not self._is_novel_category(cat):
                continue
            cat_slug = str(cat.get("slug") or "").lower()
            full = self._readable_posts_for_category(posts, cat_slug)
            if len(full) < _MIN_CHAPTERS:
                continue
            page = self._index_page_for_category(cat)
            title = _title_of(page) if page else _clean(str(cat.get("name") or ""))
            novels.append(
                {
                    "title": title,
                    "slug": cat_slug,
                    "url": f"{self._home}category/{cat_slug}/",
                    "page_slug": str(page.get("slug") or "") if page else "",
                    "chapters": len(full),
                }
            )
        novels.sort(key=lambda r: str(r["title"]).casefold())
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels on {self._home}")
        return novels

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._catalog_data is None:
            self._catalog_data = self._build_catalog()
        return self._catalog_data

    def _catalog_results(self) -> List[SearchResult]:
        return [
            SearchResult(
                title=str(r["title"]),
                url=str(r["url"]),
                info=f"{r['chapters']} chapters",
            )
            for r in self._catalog()
        ]

    def search(self, query: str) -> List[SearchResult]:
        terms = [t for t in query.casefold().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog_results() if all(t in r.title.casefold() for t in terms)][
            :50
        ]

    # -- novel ----------------------------------------------------------- #

    def _resolve_category(self, url: str) -> Dict[str, Any]:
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

        for cat in cats:
            if str(cat.get("slug") or "").lower() == slug.lower():
                return cat

        for cat in cats:
            cat_slug = str(cat.get("slug") or "").lower()
            if _slugs_related(slug, cat_slug):
                return cat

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
        raise LNException(f"No novel category for {url}")

    def _status_for_page(self, page: Optional[Dict[str, Any]]) -> NovelStatus:
        if not page:
            return NovelStatus.unknown
        parent = self._page_parent_slug(page)
        if parent == "dropped":
            return NovelStatus.cancelled
        if parent == "completed":
            return NovelStatus.completed
        return NovelStatus.unknown

    def read_novel(self, novel: Novel) -> None:
        cat = self._resolve_category(novel.url)
        cat_slug = str(cat.get("slug") or "").lower()
        cat_name = _clean(str(cat.get("name") or ""))

        posts = self._fetch_category_posts(cat_slug)
        if not posts:
            raise LNException(f"No posts for {novel.url}")

        page = self._index_page_for_category(cat)
        if not page:
            page = self._fetch_page_by_slug(cat_slug)

        page_content = str((page or {}).get("content") or "")

        title = self._extract_meta_field(page_content, _TITLE_LINE_RE)
        page_title = _title_of(page) if page else ""
        if title and _starts_with_non_latin(title):
            novel.title = page_title or cat_name
            if title != novel.title:
                novel.alternative_titles = [title]
        else:
            novel.title = title or page_title or cat_name

        author = self._extract_meta_field(page_content, _AUTHOR_LINE_RE)
        if author:
            novel.author = ", ".join(_clean_author(author))

        genre = self._extract_meta_field(page_content, _GENRE_LINE_RE)
        if genre:
            novel.genres = _split_csv(genre)

        synopsis = self._extract_synopsis(page_content)
        if synopsis:
            novel.synopsis = synopsis

        cover = self._extract_cover(page_content)
        if cover:
            novel.cover_url = cover

        status = self._status_for_page(page)
        novel.status = status.value
        novel.translators = ["AdCaelum"]

        vol_map = self._toc_volume_map(page_content)
        title_map = self._toc_title_map(page_content)

        self._bodies = {}
        seen: Set[str] = set()
        locked = 0
        stubs = 0
        volume_ids: Dict[str, int] = {}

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

            slug = _url_path_slug(url).lower()
            chapter_title = title_map.get(slug) or _title_of(post)
            vol_name = vol_map.get(slug, "")
            if vol_name not in volume_ids:
                vid = len(volume_ids) + 1
                volume_ids[vol_name] = vid
                novel.add_volume(id=vid, title=vol_name)
            vol_id = volume_ids[vol_name]

            self._bodies[url] = str(post.get("content") or "").strip()
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                url=url,
                title=chapter_title,
                volume=vol_id,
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

        soup = self.scraper.make_soup(html)

        # Remove WordPress end-of-post navigation (Previous/Next/Table of Contents).
        for div in list(soup.find_all("div")):
            parts = [
                " ".join(p.get_text(" ", strip=True).lower().split()) for p in div.find_all("p")
            ]
            if parts and all(t in _NAV_TEXTS for t in parts) and any(t.strip() for t in parts):
                prev = div.previous_sibling
                if prev and prev.name == "hr":
                    prev.decompose()
                div.decompose()

        chapter.body = self.cleaner.extract_contents(soup.body or soup)
