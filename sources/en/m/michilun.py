"""Michilun Translations (michilun.wordpress.com) — fan translations of Chinese
and Japanese web/light novels, read through the public WordPress.com API
(``public-api.wordpress.com/rest/v1.1/sites/<host>/``). The blog host itself
may answer the scraper with a browser check, so all traffic goes to the public
API and the blog host is never fetched.

Novels are WordPress post categories and chapters their posts, oldest first.
Index pages (WordPress pages) carry the synopsis, author, cover and a table of
contents that gives the volume/arc grouping and the reading order; chapter
titles come from the post titles. Non-novel categories (reviews,
announcements, recruitment/requests) and non-story pages are excluded.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, quote, unquote, urlparse

from bs4 import Tag

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)
from lncrawl.exceptions import LNException

_SITE_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    m = _SITE_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


logger = logging.getLogger(__name__)

_HOST = "michilun.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_SCAN_FIELDS = "ID,title,URL,slug,date,categories,type,content"
_PAGE_FIELDS = "ID,title,URL,slug,content,featured_image,type,parent"
_CAT_FIELDS = "ID,name,slug,post_count,description"
_MAX_PAGES = 10
# Part of the catalog cache key: bump it when the catalog shape changes.
_CATALOG_VERSION = 1
_MIN_CATALOG = 5

# Site-level non-novel category buckets (not novel names).
_NON_NOVEL_CAT_RE = re.compile(
    r"^(?:uncategorized|announcements?|messages?|recommendations?(?:-and-reviews)?"
    r"|reviews?|recruit(?:ment)?s?|requests?)$",
    re.IGNORECASE,
)

# Root pages that are never novel index pages (site chrome / listings).
_NON_NOVEL_PAGE_RE = re.compile(
    r"^(?:home|about(?:-\d+)?|contact(?:-us)?(?:-\d+)?|recruitment|request-support"
    r"|side-projects|ongoing-translations(?:-\d+)?|completed-novels"
    r"|chinese-novels|japanese-novels|recommendations-and-reviews)$",
    re.IGNORECASE,
)

_BAD_COVER_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|"
    r"kofi|ko-fi|buymeacoffee|buy-me-a-coffee|paypal|donat(?:e|ion)|patreon",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)

# Volume/arc marker on an index page (bold-only paragraph).
_VOLUME_MARKER_RE = re.compile(r"\b(?:volume|arc|book|season)\b|arc\s*[:：]?$", re.IGNORECASE)
_META_LABEL_RE = re.compile(
    r"^(?:original\s+)?(?:synopsis|description|summary|author|status|genre|tags?"
    r"|link|raws?|translator|other\s+information)\s*[:：]?\s*$",
    re.IGNORECASE,
)

_AUTHOR_LINE_RE = re.compile(
    r"^(?:Original\s+)?[Aa]uthor\s*[:：]\s*(.+)$",
)
_SYN_START_RE = re.compile(
    r"^(?:Original\s+)?(?:Synopsis|Description|Summary)\s*[:：]?\s*(.*)$",
    re.IGNORECASE,
)
_SYN_STOP_RE = re.compile(
    r"^(?:content\s+list|table\s+of\s+contents|toc)\s*[:：]?$"
    r"|^(?:here\s+is\b.*\b(?:review|link)\b|click\s+here\b|i\s+heard\s+rumors\b"
    r"|this\s+was\s+previously\b|there\s+is\s+a\b.*\badaptation\b"
    r"|other\s+information\s*:|adapted\s+to\b|synopsis\s+from\b"
    r"|links?\s*:|link\s*:|t/?n\s*:|\*t/?n\s*:|note\s*:|disclaimer\s*:)",
    re.IGNORECASE,
)
# Sentence-like stop notes that may appear mid-block: truncate before them.
_SYN_INLINE_STOP_RE = re.compile(
    r"(?:here\s+is\b.*\b(?:review|link)\b|click\s+here\b|i\s+heard\s+rumors\b"
    r"|this\s+was\s+previously\b|there\s+is\s+a\b.*\badaptation\b"
    r"|adapted\s+to\b)",
    re.IGNORECASE,
)
_META_SKIP_RE = re.compile(
    r"^(?:Original\s+)?(?:Author|Status|Genre|Tags?|Raws?|Translator|"
    r"Number\s+of\s+Chapters|Release\s+Schedule)\s*[:：]",
    re.IGNORECASE,
)

_CHAPTERISH_RE = re.compile(
    r"\b(?:chapter|ch\.?\s*\d|prologue|epilogue|afterword|extra|interlude|finale)\b",
    re.IGNORECASE,
)
_POST_PATH_RE = re.compile(r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$")

_WATERMARK_RE = re.compile(
    r"^\s*free\s+and\s+original\s+at\s+michilun\s+translations\.?\s*$",
    re.IGNORECASE,
)
_SIDE_PROJECT_NOTE_RE = re.compile(
    r"this\s+is\s+a\s+side\s+project\b.*\bsporadic\b",
    re.IGNORECASE,
)

_STATUS_RE = {
    NovelStatus.completed: re.compile(r"\b(?:complete|completed|finished)\b", re.IGNORECASE),
    NovelStatus.cancelled: re.compile(r"\b(?:dropped|cancelled|canceled)\b", re.IGNORECASE),
    NovelStatus.hiatus: re.compile(r"\b(?:hiatus|on\s+hold)\b", re.IGNORECASE),
    NovelStatus.ongoing: re.compile(r"\b(?:ongoing|wip|in\s+progress)\b", re.IGNORECASE),
}


def _clean(text: str) -> str:
    text = unescape(text or "").replace("\ufeff", "").replace("\u200b", "")
    return " ".join(text.split())


def _norm(text: str) -> str:
    text = _clean(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"\s+", " ", text).strip()


def _slug_key(slug: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (slug or "").lower())


def _slug_norm(slug: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "", (slug or "").lower())
    return re.sub(r"(.)\1+", r"\1", s)


def _url_path(url: str) -> str:
    return unquote(urlparse(url or "").path).rstrip("/")


def _url_slug(url: str) -> str:
    return _url_path(url).rsplit("/", 1)[-1]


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
        # already a photon URL or an external image URL
        if clean.startswith(("https://i0.wp.com/", "https://i1.wp.com/")):
            return clean
        return _wp_photon_url(clean)
    return None


def _is_password(post: Dict[str, Any]) -> bool:
    content = str(post.get("content") or "")
    return bool(post.get("password")) or "post-password-form" in content


def _title_of(item: Dict[str, Any]) -> str:
    return _clean(str(item.get("title") or ""))


def _same_host(url: str) -> bool:
    try:
        host = (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return False
    return host in {_HOST, "www." + _HOST}


def _is_post_like_url(url: str) -> bool:
    if not _same_host(url):
        return False
    return bool(_POST_PATH_RE.match(urlparse(url).path or ""))


def _shortlink_id(url: str) -> Optional[int]:
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host not in {_HOST, "www." + _HOST}:
        return None
    qs = parse_qs(parsed.query)
    vals = qs.get("p")
    if not vals:
        return None
    try:
        return int(vals[0])
    except (TypeError, ValueError) as _:
        return None


def _slugs_related(page_slug: str, cat_slug: str) -> bool:
    a = _slug_key(page_slug)
    b = _slug_key(cat_slug)
    if not a or not b:
        return False
    if a == b or a in b or b in a:
        return True
    # small edit distance (handles minor slug variants)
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


def _lines_from_html(html: str) -> List[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|ul|ol|tr|blockquote|pre)>",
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


def _status_from_text(*parts: str) -> Optional[NovelStatus]:
    text = " ".join(p for p in parts if p)
    for status, rx in _STATUS_RE.items():
        if rx.search(text):
            return status
    return None


def _flexible_prefix_re(prefix: str) -> re.Pattern[str]:
    parts: List[str] = []
    for ch in prefix:
        if ch in {" ", "\t", "\u00a0"}:
            parts.append(r"\s+")
        elif ch in {"-", "\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2015"}:
            parts.append(r"[-\u2010-\u2015]+")
        elif ch in {"'", "\u2019", "\u2018", "\u02bc"}:
            parts.append(r"['\u2019\u2018\u02bc]")
        elif ch in {'"', "\u201c", "\u201d"}:
            parts.append(r'["\u201c\u201d]')
        else:
            parts.append(re.escape(ch))
    return re.compile(
        r"^\s*" + "".join(parts) + r"\s*[:\-\u2010-\u2015]?\s*",
        re.IGNORECASE,
    )


def _strip_novel_prefix(title: str, novel_title: str, cat_name: str) -> str:
    cleaned = _clean(title)
    if not cleaned:
        return cleaned
    candidates: List[str] = []
    for name in (novel_title, cat_name):
        name = _clean(name)
        if not name:
            continue
        candidates.append(name)
        no_status = re.sub(
            r"\s*[\(\[]\s*(?:complete|completed|ongoing|hiatus|dropped)\s*[\)\]]\s*$",
            "",
            name,
            flags=re.IGNORECASE,
        ).strip()
        if no_status and no_status != name:
            candidates.append(no_status)
        no_paren = re.sub(r"\s*[\(\（][^)\）]*[\)\）]\s*$", "", name).strip()
        if no_paren and len(no_paren) >= 4 and no_paren != name:
            candidates.append(no_paren)
        no_cjk = re.sub(
            r"[\s\u2E80-\u9FFF\uF900-\uFAFF\u3000-\u303F]+$",
            "",
            name,
        )
        no_cjk = re.sub(r"^[ \-:\u2010-\u2015]+|[ \-:\u2010-\u2015]+$", "", no_cjk)
        if no_cjk and len(no_cjk) >= 4 and no_cjk != name:
            candidates.append(no_cjk)
        pieces = re.split(r"\s*[-\u2010-\u2015]\s*", name, maxsplit=1)
        if len(pieces) == 2 and len(pieces[1].strip()) >= 4:
            tail = pieces[1].strip()
            candidates.append(tail)
            tail2 = re.sub(r"\s*[\(\（][^)\）]*[\)\）]\s*$", "", tail).strip()
            if tail2 and len(tail2) >= 4:
                candidates.append(tail2)

    seen: Set[str] = set()
    uniq: List[str] = []
    for cand in sorted(candidates, key=len, reverse=True):
        key = _norm(cand)
        if len(key) < 4 or key in seen:
            continue
        seen.add(key)
        uniq.append(cand)

    norm_title = _norm(cleaned)
    for cand in uniq:
        key = _norm(cand)
        if not norm_title.startswith(key):
            continue
        m = _flexible_prefix_re(_clean(cand)).match(cleaned)
        if not m:
            continue
        rest = cleaned[m.end() :].strip()
        if rest:
            return rest
    return cleaned


def _strip_leading_volume(title: str) -> str:
    m = re.match(
        r"^(?:Volume|Vol\.?|Arc|Book|Season)\s*\d+\s*[-\u2010-\u2015:]?\s*"
        r"(?=(?:Chapter|Ch\.?|Prologue|Epilogue|Part|Extra|Interlude|Finale|Afterword|Side\s+Story)\b)",
        title,
        re.IGNORECASE,
    )
    if m:
        rest = title[m.end() :].strip()
        if rest:
            return rest
    return title


def _strip_novel_parens(title: str, *novel_names: str) -> str:
    # Remove parenthesized tokens that belong to the novel name, not the chapter.
    result = title
    for name in novel_names:
        for m in re.finditer(r"[\(\（]([^)\）]+)[\)\）]", name or ""):
            token = m.group(1).strip()
            if not token or len(token) < 2:
                continue
            if re.search(
                r"\b(?:part|chapter|ch\.?|vol|volume|episode|ep\.?)\b",
                token,
                re.IGNORECASE,
            ):
                continue
            pat = re.compile(r"\s*[\(\（]\s*" + re.escape(token) + r"\s*[\)\）]\s*")
            result2 = " ".join(pat.sub(" ", result).split()).strip()
            if result2:
                result = result2
    return result


def _nums_in_slug(slug: str) -> List[str]:
    return re.findall(r"\d+(?:\.\d+)?", slug or "")


def _closest_post_by_slug(
    slug: str, posts: List[Dict[str, Any]], seen: Set[Any]
) -> Optional[Dict[str, Any]]:
    if not slug:
        return None
    from difflib import SequenceMatcher

    want_nums = _nums_in_slug(slug)
    best: Optional[Dict[str, Any]] = None
    best_ratio = 0.0
    for post in posts:
        if post.get("ID") in seen:
            continue
        pslug = str(post.get("slug") or "").lower().strip()
        if not pslug:
            continue
        pnums = _nums_in_slug(pslug)
        # Only fuzzy-match when both slugs have the same number sequence.
        if not want_nums or not pnums or want_nums != pnums:
            continue
        ratio = SequenceMatcher(None, slug, pslug).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best = post
    if best is not None and best_ratio >= 0.72:
        return best
    return None


class MichilunCrawler(CrawlerTemplate):
    base_url = ["https://michilun.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._categories_cache: Optional[List[Dict[str, Any]]] = None
        self._pages_cache: Optional[List[Dict[str, Any]]] = None
        self._bodies: Dict[str, str] = {}

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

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
                    raise LNException(f"No posts returned by {self._home()}")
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

    def _fetch_post_by_slug(self, slug: str) -> Optional[Dict[str, Any]]:
        data = self._get_json_api(f"/posts/slug:{quote(slug, safe='')}?fields={_SCAN_FIELDS}")
        if isinstance(data, dict) and data.get("ID"):
            return data
        return None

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

    @staticmethod
    def _is_chapter_post(post: Dict[str, Any]) -> bool:
        if _is_password(post):
            return False
        url = str(post.get("URL") or "")
        return _is_post_like_url(url)

    @staticmethod
    def _is_root_page(page: Dict[str, Any]) -> bool:
        parent = page.get("parent")
        if isinstance(parent, dict):
            return parent.get("ID") in (None, 0, False)
        return not parent

    @staticmethod
    def _is_meta_page(page: Dict[str, Any]) -> bool:
        slug = str(page.get("slug") or "").lower()
        title = _title_of(page)
        if not slug:
            return True
        if _NON_NOVEL_PAGE_RE.match(slug):
            return True
        return _norm(title) in {
            "about",
            "contact us",
            "contact",
            "home",
            "side projects",
        }

    def _index_page_for_category(self, cat: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        cat_slug = str(cat.get("slug") or "").lower()
        cat_name = _clean(str(cat.get("name") or ""))
        cat_name_norm = _norm(cat_name)
        # strip "Side Projects - " for matching
        cat_name_tail = re.split(r"\s*[-\u2010-\u2015]\s*", cat_name, maxsplit=1)
        cat_tail_norm = _norm(cat_name_tail[1]) if len(cat_name_tail) == 2 else cat_name_norm

        best: Optional[Dict[str, Any]] = None
        best_score = -1
        for page in self._fetch_pages():
            if not self._is_root_page(page):
                continue
            if self._is_meta_page(page):
                continue
            pslug = str(page.get("slug") or "").lower()
            ptitle = _clean(str(page.get("title") or ""))
            ptitle_norm = _norm(ptitle)
            if not pslug or not ptitle:
                continue

            score = -1
            if pslug == cat_slug:
                score = 100
            elif _slugs_related(pslug, cat_slug):
                score = 80
            elif ptitle_norm and cat_name_norm and ptitle_norm == cat_name_norm:
                score = 90
            elif (
                ptitle_norm
                and cat_tail_norm
                and len(cat_tail_norm) >= 6
                and (cat_tail_norm in ptitle_norm or ptitle_norm in cat_tail_norm)
            ):
                score = 70
            elif (
                ptitle_norm
                and cat_name_norm
                and len(cat_name_norm) >= 6
                and (cat_name_norm in ptitle_norm or ptitle_norm in cat_name_norm)
            ):
                score = 60

            # Boost pages that actually contain chapter links.
            if score >= 0:
                chapter_links = self._chapter_links_from_page(page)
                if chapter_links:
                    score += 10
                else:
                    # A page with no chapter links is unlikely to be the novel index.
                    score -= 20

            if score > best_score:
                best_score = score
                best = page

        return best if best_score >= 40 else None

    def _chapter_links_from_page(self, page: Dict[str, Any]) -> List[str]:
        """Same-host chapter-like links from an index page, in document order."""
        content = str(page.get("content") or "")
        out: List[str] = []
        seen: Set[str] = set()
        for m in re.finditer(
            r"""<a\b[^>]*href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""",
            content,
            flags=re.IGNORECASE | re.DOTALL,
        ):
            href = unescape(m.group(1) or "").strip()
            if not href:
                continue
            if not _same_host(href):
                continue
            label = _clean(re.sub(r"<[^>]+>", " ", m.group(2) or ""))
            if _is_post_like_url(href) or _shortlink_id(href) is not None:
                # Skip obvious non-chapter links.
                if "/category/" in href or "/tag/" in href or "/author/" in href:
                    continue
                norm_label = _norm(label)
                if norm_label in {"this post", "here", "click here", "link", "review"}:
                    continue
                key = href
                if key in seen:
                    continue
                seen.add(key)
                out.append(href)
        return out

    @staticmethod
    def _link_key(url: str) -> str:
        pid = _shortlink_id(url)
        if pid is not None:
            return f"id:{pid}"
        path = _url_path(url)
        if not path:
            return ""
        return "path:" + path.lower()

    @staticmethod
    def _post_key(post: Dict[str, Any]) -> str:
        path = _url_path(str(post.get("URL") or ""))
        return "path:" + path.lower() if path else ""

    @staticmethod
    def _post_id_key(post: Dict[str, Any]) -> str:
        pid = post.get("ID")
        return f"id:{pid}" if pid is not None else ""

    @staticmethod
    def _volume_name_to_id(name: str, novel: Novel, by_name: Dict[str, int]) -> int:
        if not name:
            name = "Chapters"
        existing = by_name.get(name)
        if existing is not None:
            return existing
        vid = len(novel.volumes) + 1
        novel.add_volume(id=vid, title=name)
        by_name[name] = vid
        return vid

    # -- metadata -------------------------------------------------------- #

    @staticmethod
    def _extract_author(index_html: str) -> Optional[str]:
        for line in _lines_from_html(index_html):
            m = _AUTHOR_LINE_RE.match(line)
            if not m:
                continue
            value = _clean(m.group(1))
            value = re.sub(r"^[\s:：]+", "", value).strip()
            if value:
                return value
        return None

    @staticmethod
    def _extract_synopsis(index_html: str, title: str) -> str:
        if not index_html:
            return ""
        soup = MichilunCrawler._soup_from_html(index_html)
        blocks: List[Tuple[str, str]] = []  # (kind, text)
        for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
            text = _clean(el.get_text(" ", strip=True))
            if not text:
                continue
            # Detect if this block is a link-heavy TOC entry (chapter list).
            links = el.find_all("a", href=True)
            chapter_link = False
            for a in links:
                href = str(a.get("href") or "")
                if _is_post_like_url(href) or _shortlink_id(href) is not None:
                    chapter_link = True
                    break
            kind = "link" if chapter_link else el.name or "p"
            blocks.append((kind, text))

        title_norm = _norm(title)
        # Find synopsis start.
        start_idx: Optional[int] = None
        inline: str = ""
        for i, (kind, text) in enumerate(blocks):
            if kind == "link":
                continue
            m = _SYN_START_RE.match(text)
            if m:
                start_idx = i
                inline = _clean(m.group(1) or "")
                break
        if start_idx is None:
            # No explicit synopsis label: start after title/author lines.
            for i, (kind, text) in enumerate(blocks):
                if kind == "link":
                    start_idx = i
                    break
                if _SYN_STOP_RE.match(text):
                    start_idx = i
                    break
                if _VOLUME_MARKER_RE.search(text) and len(text) < 120:
                    # likely start of TOC
                    start_idx = i
                    break
                # skip title / author / metadata
                if title_norm and _norm(text) == title_norm:
                    continue
                if _AUTHOR_LINE_RE.match(text) or _META_SKIP_RE.match(text):
                    continue
                # skip short title-like line at very beginning
                if i == 0 and len(text) < 120:
                    # could be title; check if next is author/synopsis
                    continue
                start_idx = i
                break

        out: List[str] = []
        if start_idx is not None and inline:
            out.append(inline)

        started = start_idx is not None
        skip_start = (
            start_idx is not None
            and start_idx < len(blocks)
            and bool(_SYN_START_RE.match(blocks[start_idx][1]))
        )
        for i, (kind, text) in enumerate(blocks):
            if not started:
                break
            if i < start_idx:  # type: ignore[operator]  # start_idx is not None when started
                continue
            if i == start_idx and skip_start:
                # synopsis label line already consumed (inline text kept above)
                continue
            if kind == "link":
                if out:
                    break
                continue
            if _SYN_STOP_RE.match(text):
                if out:
                    break
                continue
            inline_stop = _SYN_INLINE_STOP_RE.search(text)
            if inline_stop and inline_stop.start() > 0:
                before = text[: inline_stop.start()].rstrip()
                if before:
                    out.append(before)
                if out:
                    break
                continue
            if (
                _VOLUME_MARKER_RE.search(text)
                and len(text) < 120
                and not re.search(r"[.…!?。！？]\s*$", text)
            ):
                # arc/volume marker -> TOC starts
                if out:
                    break
                continue
            if (
                _CHAPTERISH_RE.search(text)
                and len(text) < 200
                and out
                and re.match(
                    r"^(?:chapter|prologue|epilogue|volume)\b",
                    text.strip(),
                    re.IGNORECASE,
                )
            ):
                # chapter list entry without a direct link in this element
                # but could be a TOC label like "Chapter 1: ..." followed by nested links
                # be conservative: only stop if it looks like a TOC line
                # (starts with Chapter/Prologue and has no long sentence)
                break
            if _AUTHOR_LINE_RE.match(text) or _META_SKIP_RE.match(text):
                continue
            if _META_LABEL_RE.match(text):
                continue
            # skip title echoes
            if title_norm and _norm(text) == title_norm:
                continue
            # skip image-only caption-like very short lines at start
            if not out and len(text) < 15:
                continue
            out.append(text)
            if sum(len(x) for x in out) > 4000:
                break

        # Clean up: drop trailing review/link lines that slipped through.
        cleaned: List[str] = []
        for line in out:
            if _SYN_STOP_RE.match(line):
                if cleaned:
                    break
                continue
            inline_stop = _SYN_INLINE_STOP_RE.search(line)
            if inline_stop and inline_stop.start() > 0:
                before = line[: inline_stop.start()].rstrip()
                if before:
                    cleaned.append(before)
                break
            if _AUTHOR_LINE_RE.match(line) or _META_SKIP_RE.match(line):
                continue
            if title_norm and _norm(line) == title_norm:
                continue
            cleaned.append(line)

        result = "\n\n".join(cleaned).strip()
        # Remove a trailing "T/n:" that may have been joined in.
        result = re.sub(
            r"\n\n(?:\*?T/?n\s*:.*)$",
            "",
            result,
            flags=re.IGNORECASE | re.DOTALL,
        ).strip()
        if len(result) < 10:
            return ""
        return result[:4000]

    @staticmethod
    def _soup_from_html(html: str) -> PageSoup:
        return PageSoup.create(f"<div>{html}</div>")

    @staticmethod
    def _extract_cover(index_html: str) -> Optional[str]:
        if not index_html:
            return None
        soup = MichilunCrawler._soup_from_html(index_html)
        for img in soup.find_all("img"):
            src = str(img.get("data-src") or img.get("src") or "")
            url = _img_url(src)
            if url:
                return url
        return None

    @staticmethod
    def _status_from_title(title: str) -> Optional[NovelStatus]:
        t = _clean(title)
        if re.search(r"\[\s*completed?\s*\]|\(\s*completed?\s*\)", t, re.IGNORECASE):
            return NovelStatus.completed
        if re.search(r"\[\s*dropped\s*\]|\(\s*dropped\s*\)", t, re.IGNORECASE):
            return NovelStatus.cancelled
        if re.search(r"\[\s*hiatus\s*\]|\(\s*hiatus\s*\)", t, re.IGNORECASE):
            return NovelStatus.hiatus
        if re.search(r"\[\s*ongoing\s*\]|\(\s*ongoing\s*\)", t, re.IGNORECASE):
            return NovelStatus.ongoing
        return None

    @staticmethod
    def _clean_novel_title(title: str) -> str:
        t = _clean(title)
        # remove status markers
        t = re.sub(
            r"\s*[\(\[]\s*(?:complete|completed|ongoing|hiatus|dropped)\s*[\)\]]\s*$",
            "",
            t,
            flags=re.IGNORECASE,
        ).strip()
        # If title contains " (Chinese/Japanese name) Chinese chars", keep the English main part
        # but preserve meaningful parenthesized romanized name.
        # Common form: "Song in the Peach Blossoms (Ge Jin Tao Hua) 歌尽桃花"
        # Keep: "Song in the Peach Blossoms (Ge Jin Tao Hua)" — but also acceptable to keep full.
        # Better: remove trailing CJK block after a space, keep rest.
        t2 = re.sub(r"[\s\u2E80-\u9FFF\uF900-\uFAFF\u3000-\u303F]+$", "", t)
        t2 = re.sub(r"^[ \-:\u2010-\u2015]+|[ \-:\u2010-\u2015]+$", "", t2)
        if t2 and len(t2) >= 4:
            t = t2
        # collapse whitespace
        t = re.sub(r"\s+", " ", t).strip()
        return t or _clean(title)

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> List[Dict[str, Any]]:
        cats = self._fetch_categories()
        self._fetch_pages()
        posts = self._fetch_all_posts()

        # Map post URL path/id to post for quick lookup.
        posts_by_cat: Dict[str, List[Dict[str, Any]]] = {}
        for post in posts:
            for slug in self._post_category_slugs(post):
                posts_by_cat.setdefault(slug, []).append(post)

        novels: List[Dict[str, Any]] = []
        for cat in cats:
            if not self._is_novel_category(cat):
                continue
            cat_slug = str(cat.get("slug") or "").lower()
            cat_posts = [p for p in posts_by_cat.get(cat_slug, []) if self._is_chapter_post(p)]
            if not cat_posts:
                continue
            page = self._index_page_for_category(cat)
            title = _title_of(page) if page else _clean(str(cat.get("name") or ""))
            title = self._clean_novel_title(title) or _clean(str(cat.get("name") or ""))
            novels.append(
                {
                    "title": title,
                    "slug": cat_slug,
                    "url": f"{self._home()}category/{cat_slug}/",
                    "page_slug": str(page.get("slug") or "") if page else "",
                    "chapters": len(cat_posts),
                }
            )

        novels.sort(key=lambda r: str(r["title"]).casefold())
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels on {self._home()}")
        return novels

    def _catalog(self) -> List[Dict[str, Any]]:
        return self._build_catalog()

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
        cat_by_slug = {str(c.get("slug") or "").lower(): c for c in cats if c.get("slug")}

        # /category/<slug>/
        m = re.match(r"^category/([^/]+)", path)
        if m:
            wanted = m.group(1).lower()
            cat = cat_by_slug.get(wanted)
            if cat is not None:
                return cat
            raise LNException(f"No novel category for {url}")

        slug = path.rsplit("/", 1)[-1] if path else ""
        if not slug:
            raise LNException(f"No novel in URL: {url}")

        # Direct category slug.
        cat = cat_by_slug.get(slug.lower())
        if cat is not None:
            return cat

        # Normalized slug match.
        for cslug, cat in cat_by_slug.items():
            if _slugs_related(slug, cslug):
                return cat

        # Index page slug -> match to category.
        page = self._fetch_page_by_slug(slug)
        if page and self._is_root_page(page) and not self._is_meta_page(page):
            owner = self._match_page_to_category(page, cats)
            if owner is not None:
                return owner

        # Chapter post URL -> look up post and find its novel category.
        post = self._fetch_post_by_slug(slug)
        if post:
            for cslug in self._post_category_slugs(post):
                cat = cat_by_slug.get(cslug)
                if cat is not None:
                    return cat

        # Title match via index page.
        if page:
            ptitle = _norm(_title_of(page))
            for cat in cats:
                cname = _norm(str(cat.get("name") or ""))
                if cname and ptitle and (cname == ptitle or cname in ptitle or ptitle in cname):
                    return cat

        raise LNException(f"No novel category for {url}")

    def _match_page_to_category(
        self, page: Dict[str, Any], cats: List[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        pslug = str(page.get("slug") or "").lower()
        ptitle_norm = _norm(_title_of(page))
        best: Optional[Dict[str, Any]] = None
        best_score = -1
        for cat in cats:
            cslug = str(cat.get("slug") or "").lower()
            cname = _clean(str(cat.get("name") or ""))
            cname_norm = _norm(cname)
            tail = re.split(r"\s*[-\u2010-\u2015]\s*", cname, maxsplit=1)
            tail_norm = _norm(tail[1]) if len(tail) == 2 else cname_norm
            score = -1
            if pslug == cslug:
                score = 100
            elif _slugs_related(pslug, cslug):
                score = 80
            elif ptitle_norm and cname_norm and ptitle_norm == cname_norm:
                score = 90
            elif (
                ptitle_norm
                and tail_norm
                and len(tail_norm) >= 6
                and (tail_norm in ptitle_norm or ptitle_norm in tail_norm)
            ):
                score = 70
            elif (
                ptitle_norm
                and cname_norm
                and len(cname_norm) >= 6
                and (cname_norm in ptitle_norm or ptitle_norm in cname_norm)
            ):
                score = 60
            if score > best_score:
                best_score = score
                best = cat
        return best if best_score >= 40 else None

    def _order_posts(
        self,
        posts: List[Dict[str, Any]],
        index_page: Optional[Dict[str, Any]],
    ) -> List[Tuple[Dict[str, Any], str]]:
        """Return [(post, volume_name)] in reading order."""
        if not posts:
            return []

        by_path: Dict[str, Dict[str, Any]] = {}
        by_id: Dict[str, Dict[str, Any]] = {}
        by_slug: Dict[str, Dict[str, Any]] = {}
        by_slug_norm: Dict[str, Dict[str, Any]] = {}
        for post in posts:
            pk = self._post_key(post)
            if pk:
                by_path[pk] = post
            ik = self._post_id_key(post)
            if ik:
                by_id[ik] = post
            slug = str(post.get("slug") or "").lower().strip()
            if slug:
                by_slug[slug] = post
                sn = _slug_norm(slug)
                if sn:
                    by_slug_norm[sn] = post

        ordered: List[Tuple[Dict[str, Any], str]] = []
        seen: Set[Any] = set()

        if index_page:
            content = str(index_page.get("content") or "")
            if content:
                soup = self.scraper.make_soup(content)
                current_volume = ""
                for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "a"]):
                    name = (el.name or "").lower()
                    if name in {"p", "h1", "h2", "h3", "h4", "h5", "h6"}:
                        text = _clean(el.get_text(" ", strip=True))
                        if not text or len(text) > 120:
                            continue
                        is_bold_only = False
                        if name == "p":
                            strongs = el.find_all(["strong", "b"])
                            if strongs:
                                strong_text = _clean(
                                    " ".join(s.get_text(" ", strip=True) for s in strongs)
                                )
                                if _norm(strong_text) == _norm(text):
                                    is_bold_only = True
                        is_heading = name in {"h1", "h2", "h3", "h4", "h5", "h6"}
                        if not (is_bold_only or is_heading):
                            continue
                        if _META_LABEL_RE.match(text):
                            continue
                        if _norm(text) in {
                            "content list",
                            "table of contents",
                            "toc",
                            "contents",
                        }:
                            continue
                        if _VOLUME_MARKER_RE.search(text) and not _CHAPTERISH_RE.search(text):
                            current_volume = text.strip()
                        continue

                    if name == "a":
                        href = unescape(str(el.get("href") or "").strip())
                        if not href or not _same_host(href):
                            continue
                        if not _is_post_like_url(href) and _shortlink_id(href) is None:
                            continue
                        key = self._link_key(href)
                        matched: Optional[Dict[str, Any]] = None
                        if key.startswith("id:"):
                            matched = by_id.get(key)
                        else:
                            matched = by_path.get(key)
                            if matched is None:
                                slug = _url_slug(href).lower()
                                if slug:
                                    matched = by_slug.get(slug)
                                    if matched is None:
                                        matched = by_slug_norm.get(_slug_norm(slug))
                                    if matched is None:
                                        matched = _closest_post_by_slug(slug, posts, seen)
                        if matched is None:
                            continue
                        pid = matched.get("ID")
                        if pid in seen:
                            continue
                        seen.add(pid)
                        ordered.append((matched, current_volume))

        # Append any category posts not referenced by TOC, in date order.
        remaining = [p for p in posts if p.get("ID") not in seen]
        remaining.sort(key=lambda p: str(p.get("date") or ""))
        for post in remaining:
            ordered.append((post, ""))

        return ordered

    def read_novel(self, novel: Novel) -> None:
        cat = self._resolve_category(novel.url)
        cat_slug = str(cat.get("slug") or "").lower()
        cat_name = _clean(str(cat.get("name") or ""))

        posts = self._fetch_category_posts(cat_slug)
        if not posts:
            raise LNException(f"No posts for {novel.url}")

        index_page = self._index_page_for_category(cat)
        if not index_page:
            # Try fetching by category slug as a fallback.
            index_page = self._fetch_page_by_slug(cat_slug)

        index_title = _title_of(index_page) if index_page else ""
        index_html = str((index_page or {}).get("content") or "")

        title = self._clean_novel_title(index_title) or cat_name
        title = self._clean_novel_title(title) or title
        novel.title = title

        author = self._extract_author(index_html)
        if author:
            novel.author = author

        synopsis = self._extract_synopsis(index_html, index_title or title)
        if synopsis:
            novel.synopsis = synopsis

        cover = self._extract_cover(index_html)
        if cover:
            novel.cover_url = cover

        status = self._status_from_title(index_title)
        if status is None and index_html:
            # Check the opening lines of the index page for a status marker.
            head_text = " ".join(_lines_from_html(index_html)[:5])
            status = self._status_from_title(head_text)
        novel.status = status.value if status is not None else NovelStatus.unknown.value

        chapter_posts = [p for p in posts if self._is_chapter_post(p)]
        ordered = self._order_posts(chapter_posts, index_page)

        self._bodies = {}
        vol_by_name: Dict[str, int] = {}
        seen: Set[Any] = set()

        for post, volume_name in ordered:
            pid = post.get("ID")
            if pid in seen:
                continue
            seen.add(pid)

            url = str(post.get("URL") or "").strip()
            if not url:
                continue
            if _is_password(post):
                logger.info("Skipped locked chapter: %s", url)
                continue

            content = str(post.get("content") or "").strip()
            if not content:
                # No content in listing payload; skip empty.
                continue

            post_title = _strip_novel_prefix(_title_of(post), title, cat_name)
            post_title = _strip_leading_volume(post_title)
            post_title = _strip_novel_parens(post_title, title, cat_name)
            vol_id = self._volume_name_to_id(volume_name, novel, vol_by_name)
            self._bodies[url] = content
            novel.add_chapter(
                url=url,
                title=post_title,
                volume=vol_id,
            )

        if not novel.volumes:
            novel.add_volume(id=1)
            for ch in novel.chapters:
                ch.volume = 1

        if not novel.chapters:
            raise LNException(f"No readable chapter posts for {novel.url}")

    # -- chapter body ---------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        html = getattr(self, "_bodies", {}).pop(chapter.url, "")
        if not html:
            slug = _url_slug(chapter.url or "")
            if not slug:
                raise LNException(f"No chapter slug in URL: {chapter.url}")
            data = self._fetch_post_by_slug(slug)
            if not isinstance(data, dict) or not data.get("ID"):
                raise LNException(f"Chapter not found: {chapter.url}")
            if _is_password(data):
                raise LNException(f"Password-protected chapter: {chapter.url}")
            html = str(data.get("content") or "")

        if _is_password({"content": html}):
            raise LNException(f"Password-protected chapter: {chapter.url}")

        soup = self.scraper.make_soup(f"<div>{html}</div>")
        root = soup.find("div") or soup

        self._clean_chapter_soup(root)

        body = self.cleaner.extract_contents(root)
        # Remove any remaining watermark text that survived extraction.
        body = _WATERMARK_RE.sub("", body)
        # Collapse excessive blank lines.
        body = re.sub(r"\n{3,}", "\n\n", body).strip()
        chapter.body = body

    @staticmethod
    def _is_nav_text(text: str) -> bool:
        norm = _norm(text)
        if not norm:
            return False
        # Only nav tokens/punctuation.
        stripped = re.sub(
            r"\b(?:previous|prev|next|table\s+of\s+contents|toc|index)\b",
            " ",
            norm,
            flags=re.IGNORECASE,
        )
        stripped = re.sub(r"[\[\]|/\\\s·•\-–—]+", " ", stripped).strip()
        return stripped == ""

    @staticmethod
    def _clean_chapter_soup(root: PageSoup) -> None:
        # Remove nav blocks.
        for el in list(root.find_all(["p", "div", "span", "h1", "h2", "h3", "h4", "h5", "h6"])):
            text = _clean(el.get_text(" ", strip=True))
            if not text:
                continue
            if MichilunCrawler._is_nav_text(text):
                el.decompose()
                continue
            # Side project boilerplate note.
            if _SIDE_PROJECT_NOTE_RE.search(text) and len(text) < 500 and el.name == "p":
                el.decompose()
                continue

        # Remove watermark spans/text nodes.
        for el in list(root.find_all(["span", "p", "div", "font", "small"])):
            text = _clean(el.get_text(" ", strip=True))
            if _WATERMARK_RE.match(text):
                el.decompose()
                continue
            # Sometimes watermark is embedded in a longer span; remove just that span.
            if el.name == "span" and _WATERMARK_RE.match(text):
                el.decompose()

        # Remove empty hrs used as nav separators (WordPress block separator).
        for hr in list(root.find_all("hr")):
            hr.decompose()

        raw_root = root.tag
        if raw_root is None:
            return
        # Also remove leftover text nodes that are just the watermark.
        for node in list(raw_root.find_all(string=True)):
            if _WATERMARK_RE.match(_clean(str(node))):
                node.extract()

        # Remove leading/trailing empty paragraphs.
        for _ in range(2):
            for child in list(raw_root.children):
                name = getattr(child, "name", None)
                if name is None:
                    if not str(child).strip():
                        child.extract()
                        continue
                    break
                if (
                    isinstance(child, Tag)
                    and name in {"p", "div", "br"}
                    and not _clean(child.get_text(" ", strip=True))
                    and not child.find("img")
                ):
                    child.decompose()
                    continue
                break
            # from end
            children = list(raw_root.children)
            for child in reversed(children):
                name = getattr(child, "name", None)
                if name is None:
                    if not str(child).strip():
                        child.extract()
                        continue
                    break
                if (
                    isinstance(child, Tag)
                    and name in {"p", "div", "br"}
                    and not _clean(child.get_text(" ", strip=True))
                    and not child.find("img")
                ):
                    child.decompose()
                    continue
                break
