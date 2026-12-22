"""Ars BL Translations (arsbltranslations.wordpress.com) — fan translations of
Japanese/Chinese BL web and light novels, read through the public
WordPress.com REST API (``public-api.wordpress.com/rest/v1.1``). Novels are
exposed as WordPress post categories (``/category/<slug>/``); chapter posts are
the category's dated posts in date order. Some novels have an index page with
metadata (synopsis/cover/author) whose slug matches the category slug.

Mixed MTL site: "Back to the Peak" is explicitly labeled as edited machine
translation by the translator (home page / post notes) and is marked
``has_mtl=True`` and filtered out of search/browse. Other series are
human-translated. Password-protected posts are absent from the API listing and
raise ``LNException`` when downloaded directly. Off-site chapter links (e.g.
expired ``blfor.me`` pointers) are not followed.
"""

from html import unescape
import logging
import re
import time
from typing import Any, Dict, List, Optional, Set
from urllib.parse import unquote, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_HOST = "arsbltranslations.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_MAX_PAGES = 10
_CATALOG_VERSION = 1

# MTL disclosure markers (generic). Scanned in post title/excerpt/head only
# (not tail footnotes, which may mention MTL as a translation anecdote).
_MTL_RE = re.compile(
    r"\b(?:"
    r"machine[- ]translat(?:ed|ion)?"
    r"|edited\s+MTL"
    r"|\bMTL\b"
    r"|AI[- ]translat(?:ed|ion)?"
    r"|google\s+translat(?:e|ed|ion)?"
    r"|deepl\s+translat(?:e|ed|ion)?"
    r"|chatgpt"
    r")\b",
    re.IGNORECASE,
)

# Categories that are never novels.
_NON_NOVEL_CAT_RE = re.compile(
    r"^(?:uncategorized|announcement|announcements|news|blog|misc|"
    r"site[- ]?news|updates?|info|random)$",
    re.IGNORECASE,
)

# Posts that are obviously not chapter bodies.
_META_POST_RE = re.compile(
    r"\b(?:request\s+area|welcome\s+to\b|"
    r"password\s+chapter|recruit(?:ment|ing)?\b|"
    r"on\s+hiatus|hiatus\s+notice|drop(?:ped|ping)?\s+(?:notice|announcement))\b",
    re.IGNORECASE,
)
_TEASER_TITLE_RE = re.compile(r"\bteaser\b", re.IGNORECASE)

# Labels on index pages.
_META_LABEL_RE = re.compile(
    r"^(?:raws?|author|synopsis|summary|translator|editor|tl/?edit|illustrator|"
    r"artist|status|genre|tags?|chapters?|volumes?|original\s+title|"
    r"alternate\s+title|support\s+the\s+novel|title|name|acronym|"
    r"link\s+to\s+the\s+original|read\s+(?:chapter|here))\s*:?\s*",
    re.IGNORECASE,
)

_STATUS_RE = {
    NovelStatus.completed: re.compile(r"\b(?:completed?|finished|ended)\b", re.IGNORECASE),
    NovelStatus.cancelled: re.compile(
        r"\b(?:dropped|cancelled|canceled|discontinued|"
        r"will\s+not\s+be\s+continued)\b",
        re.IGNORECASE,
    ),
    NovelStatus.hiatus: re.compile(r"\b(?:hiatus|on\s+hold)\b", re.IGNORECASE),
    NovelStatus.ongoing: re.compile(
        r"\b(?:ongoing|active|in\s+progress|current(?:ly)?\s+translat)\b",
        re.IGNORECASE,
    ),
}

_BAD_COVER_RE = re.compile(
    r"(?:gravatar|wpcom-smileys|pixel\.wp\.com|emoji|s\.w\.org|"
    r"googleusercontent\.com/(?:proxy|gadgets)|"
    r"(?:^|/)(?:fireworks|placeholder|default|no-?image|logo)\b|"
    r"[?&]w=\d{1,2}(?:&|$))",
    re.IGNORECASE,
)

_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")

_SEP_RE = re.compile(r"^[\s\*•·\-—–_=~.]+$")

_PROMO_BLOCK_RE = re.compile(
    r"(?:discord\.gg/|join\s+(?:my|our|the)\s+discord\b|"
    r"ko-?fi\.com/|patreon\.com/|buy\s*me\s*a\s*coffee|"
    r"dollar[s]?\s+(?:or\s+two\s+)?to\s+spare|"
    r"contact\s+me\s+through\s+novelupdates|"
    r"submitting\s+a\s+message\s+through\s+the\s+contact\s+page|"
    r"how\s+to\s+set\s+up\s+a\s+japanese\s+renta|"
    r"refer\s+to\s+the\s+previous\s+post|"
    r"previous/next\s+(?:chapter\s+|article\s+)?(?:text\s+)?buttons|"
    r"\brecruit(?:ing|ment)\s+(?:translator|editor|proofreader|staff|team)s?\b|"
    r"\b(?:alternative\s+names?|alt(?:ernate)?\s+titles?)\s*:|"
    r"if this is your first time here|"
    r"here is chapter\s+\d+\b.*\benjoy\b)",
    re.IGNORECASE,
)


def _clean(text: str) -> str:
    return " ".join(unescape(text or "").split())


def _strip_html(text: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", text or "", flags=re.IGNORECASE)
    text = re.sub(r"</(?:p|div|li|h\d|tr|td|blockquote)>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    return unescape(text)


def _text_lines(html: str) -> List[str]:
    lines: List[str] = []
    for raw in _strip_html(html).split("\n"):
        line = " ".join(raw.split()).strip()
        if line:
            lines.append(line)
    return lines


def _norm_url(url: str) -> str:
    u = (url or "").strip().split("#")[0].rstrip("/")
    parsed = urlparse(u)
    path = unquote(parsed.path).rstrip("/").lower()
    host = (parsed.netloc or "").lower().removeprefix("www.")
    return f"{host}{path}"


def _slug_of(url: str) -> str:
    path = unquote(urlparse(url or "").path).rstrip("/")
    return path.rsplit("/", 1)[-1].lower()


def _normalize_slug(slug: str) -> str:
    slug = re.sub(r"[\s_]+", "-", (slug or "").strip().lower()).strip("-")
    return re.sub(r"-{2,}", "-", slug)


def _is_bad_cover(url: str) -> bool:
    return bool(_BAD_COVER_RE.search(url or ""))


def _photon_url(url: str) -> str:
    clean = (url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if not m:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _word_set(s: str) -> Set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(w) > 1}


def _shares_words(a: str, b: str, min_ratio: float = 0.5) -> bool:
    wa = _word_set(a)
    wb = _word_set(b)
    if not wa or not wb:
        return False
    overlap = len(wa & wb)
    return overlap >= max(2, int(len(wb) * min_ratio))


def _strip_novel_prefix(title: str, novel_title: str) -> str:
    t = " ".join((title or "").split()).strip()
    nt = " ".join((novel_title or "").split()).strip()
    if not t or not nt:
        return t

    def norm(s: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", s.lower())

    tnorm = norm(t)
    ntnorm = norm(nt)
    # Try without parenthesized parts in novel title if exact-normalized fails.
    if not ntnorm or not tnorm.startswith(ntnorm):
        nt2 = re.sub(r"\([^)]*\)", "", nt).strip()
        nt2norm = norm(nt2)
        if nt2norm and tnorm.startswith(nt2norm):
            ntnorm = nt2norm
        else:
            ntnorm = ""

    if ntnorm:
        count = 0
        cut = len(t)
        for i, ch in enumerate(t):
            if re.sub(r"[^a-z0-9]+", "", ch.lower()):
                count += 1
            if count >= len(ntnorm):
                cut = i + 1
                break
        rest = t[cut:].lstrip(" \t:-–—|")
        rest2 = re.sub(r"^by\s+[^:]{0,80}:\s*", "", rest, flags=re.IGNORECASE).strip()
        if rest2:
            rest = rest2
        if rest.strip():
            return rest.strip()

    # Fallback: strip "<prefix> - Chapter/Ch/..." when prefix resembles novel.
    m = re.match(
        r"^(.+?)\s*[-–:]\s*"
        r"((?:Ch\.?|Chapter|Part|Volume|Vol\.?|Extra|Omake|Epilogue|Prologue|"
        r"Side\s*Story|Interlude|Afterword)\b.*)$",
        t,
        re.IGNORECASE,
    )
    if m and _shares_words(m.group(1), nt):
        return m.group(2).strip()

    return t


def _post_mtl_text(post: Dict[str, Any]) -> str:
    # Title + excerpt + first lines of content only (avoid tail translator notes).
    parts = [
        _clean(str(post.get("title") or "")),
        _clean(_strip_html(str(post.get("excerpt") or ""))),
        " ".join(_text_lines(str(post.get("content") or ""))[:20]),
    ]
    return "\n".join(p for p in parts if p)


_CH_NUM_RE = re.compile(
    r"\b(?:chapter|ch\.?)\s*(\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)


def _extract_chapter_num(title: str) -> Optional[float]:
    m = _CH_NUM_RE.search(title or "")
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _parse_status(text: str) -> Optional[str]:
    for status, rx in _STATUS_RE.items():
        if rx.search(text or ""):
            return status.value
    return None


class ArsBLTranslationsCrawler(CrawlerTemplate):
    base_url = ["https://arsbltranslations.wordpress.com/"]
    language = "en"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def initialize(self) -> None:
        self._catalog_data: Optional[List[Dict[str, Any]]] = None
        self._categories_cache: Optional[List[Dict[str, Any]]] = None
        self._all_posts_cache: Dict[str, List[Dict[str, Any]]] = {}

    # -- WP.com API ------------------------------------------------------ #

    def _api_get(self, path: str, params: Dict[str, str]) -> Dict[str, Any]:
        url = _API + path
        if params:
            from urllib.parse import urlencode

            url = url + "?" + urlencode(params)
        data = self.scraper.get_json(url)
        if isinstance(data, dict):
            return data
        return {}

    def _paged_posts(
        self,
        *,
        category: Optional[str] = None,
        fields: str,
        max_pages: int = _MAX_PAGES,
    ) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        page = 1
        while page <= max_pages:
            params: Dict[str, str] = {
                "number": "100",
                "page": str(page),
                "fields": fields,
                "order": "ASC",
                "status": "publish",
            }
            if category:
                params["category"] = category
            data = self._api_get("/posts/", params)
            batch = data.get("posts") or []
            if not isinstance(batch, list) or not batch:
                break
            for item in batch:
                if isinstance(item, dict):
                    items.append(item)
            found = int(data.get("found") or 0)
            if len(items) >= found or len(batch) < 100:
                break
            page += 1
            time.sleep(0.1)
        return items

    def _fetch_categories(self) -> List[Dict[str, Any]]:
        if self._categories_cache is None:
            data = self._api_get("/categories", {"number": "100"})
            cats = data.get("categories") or []
            self._categories_cache = [c for c in cats if isinstance(c, dict)]
        return self._categories_cache

    def _fetch_category_posts(
        self,
        category_slug: str,
        *,
        fields: str,
        max_pages: int = _MAX_PAGES,
    ) -> List[Dict[str, Any]]:
        posts = self._paged_posts(
            category=category_slug,
            fields=fields,
            max_pages=max_pages,
        )
        if posts:
            return posts
        # WP.com category filter can silently return 0 for some categories.
        # Fall back to scanning all posts and filtering locally.
        cache_key = f"{fields}|{max_pages}"
        if cache_key not in self._all_posts_cache:
            self._all_posts_cache[cache_key] = self._paged_posts(
                category=None,
                fields=fields,
                max_pages=max_pages,
            )
        want = _normalize_slug(category_slug)
        out: List[Dict[str, Any]] = []
        for p in self._all_posts_cache[cache_key]:
            cats = p.get("categories")
            if not isinstance(cats, dict):
                continue
            for info in cats.values():
                if not isinstance(info, dict):
                    continue
                if _normalize_slug(str(info.get("slug") or "")) == want:
                    out.append(p)
                    break
        if out:
            logger.warning(
                "Category filter returned 0 for %s; used all-posts fallback (%d posts)",
                category_slug,
                len(out),
            )
        return out

    def _fetch_post_by_slug(self, slug: str, fields: str) -> Optional[Dict[str, Any]]:
        slug = (slug or "").strip().lstrip("/")
        if not slug:
            return None
        # Try as-is first (WP.com stores percent-encoded CJK slugs in this form).
        candidates = [slug]
        decoded = unquote(slug)
        if decoded != slug:
            candidates.append(decoded)
        # numeric suffix fallback for stale slugs (e.g. foo-2 -> foo)
        m = re.match(r"^(?P<base>.+)-(?P<n>\d+)$", decoded)
        if m and len(m.group("base")) > 3:
            base = m.group("base")
            if base not in candidates:
                candidates.append(base)
        for cand in candidates:
            try:
                data = self._api_get(f"/posts/slug:{cand}", {"fields": fields})
            except Exception as e:
                msg = str(e).lower()
                if "403" in msg or "forbidden" in msg:
                    raise LNException(f"Locked/password-protected chapter: {slug}") from e
                continue
            if isinstance(data, dict) and data.get("ID"):
                return data
        return None

    def _fetch_page_by_slug(self, slug: str) -> Optional[Dict[str, Any]]:
        slug = _normalize_slug(slug)
        if not slug:
            return None
        try:
            data = self._api_get(
                f"/posts/slug:{slug}",
                {
                    "type": "page",
                    "fields": "ID,slug,URL,title,content,excerpt,type,status,password",
                },
            )
        except Exception:  # noqa: BLE001 -- optional metadata page
            return None
        if isinstance(data, dict) and data.get("ID"):
            return data
        return None

    # -- catalog --------------------------------------------------------- #

    def _is_non_novel_category(self, slug: str, name: str) -> bool:
        s = (slug or "").strip().lower()
        n = (name or "").strip().lower()
        return bool(_NON_NOVEL_CAT_RE.match(s) or _NON_NOVEL_CAT_RE.match(n))

    def _is_chapter_post(self, post: Dict[str, Any]) -> bool:
        if str(post.get("type") or "post") != "post":
            return False
        if post.get("password"):
            return False
        title = _clean(str(post.get("title") or ""))
        slug = str(post.get("slug") or "")
        url = str(post.get("URL") or "")
        if not url or not title:
            return False
        if _META_POST_RE.search(title) or _META_POST_RE.search(slug):
            return False
        if _TEASER_TITLE_RE.search(title):
            # allow real chapters that happen to mention teaser? unlikely; keep conservative
            # "teaser translation" / "teaser" posts are not chapter bodies
            return False
        # exclude obvious non-story posts
        low = title.lower()
        return not low.startswith("announcement")

    def _detect_mtl_posts(self, posts: List[Dict[str, Any]]) -> bool:
        for post in posts[:10]:
            if _MTL_RE.search(_post_mtl_text(post)):
                return True
        return False

    def _category_result_name(self, cat: Dict[str, Any]) -> str:
        return _clean(str(cat.get("name") or cat.get("slug") or ""))

    def _build_catalog(self) -> List[Dict[str, Any]]:
        cats = self._fetch_categories()
        child_parent_ids = {
            int(c.get("parent") or 0)
            for c in cats
            if isinstance(c, dict) and int(c.get("parent") or 0)
        }

        out: List[Dict[str, Any]] = []
        for cat in cats:
            slug = str(cat.get("slug") or "").strip()
            name = self._category_result_name(cat)
            count = int(cat.get("post_count") or 0)
            cid = int(cat.get("ID") or 0)
            # Cheap prefilter: keep real short novels (>=2 posts) while
            # excluding lone 1-post teaser/fragment categories.
            if not slug or not name or count < 2:
                continue
            if cid and cid in child_parent_ids:
                continue
            if self._is_non_novel_category(slug, name):
                continue

            posts = self._fetch_category_posts(
                slug,
                fields="ID,slug,URL,title,date,excerpt,categories,type,status,password",
                max_pages=2,
            )
            chapter_posts = [p for p in posts if self._is_chapter_post(p)]
            # >=2 real chapter posts keeps short novels (e.g. 4-chapter ones)
            # while excluding lone teaser/fragment categories.
            if len(chapter_posts) < 2:
                logger.info(
                    "Skipping category %s: only %d chapter-like posts (of %d)",
                    slug,
                    len(chapter_posts),
                    len(posts),
                )
                continue

            mtl = self._detect_mtl_posts(chapter_posts)
            out.append(
                {
                    "id": cid,
                    "slug": slug,
                    "name": name,
                    "url": f"{self._home}category/{slug}/",
                    "chapters": len(chapter_posts),
                    "mtl": mtl,
                }
            )
            time.sleep(0.1)

        if not out:
            raise LNException("No novels found in arsbltranslations.wordpress.com catalog")
        return out

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._catalog_data is None:
            self._catalog_data = self._build_catalog()
        return self._catalog_data

    def _catalog_result(self, novel: Dict[str, Any]) -> SearchResult:
        info = f"{novel.get('chapters', 0)} chapters"
        return SearchResult(
            title=str(novel.get("name") or ""),
            url=str(novel.get("url") or ""),
            info=info,
        )

    def search(self, query: str) -> List[SearchResult]:
        """Search novel categories by title/slug (no on-site search endpoint)."""
        q = (query or "").strip().lower()
        if not q:
            return []
        terms = [t for t in re.split(r"\s+", q) if t]
        results: List[SearchResult] = []
        for novel in self._catalog():
            if novel.get("mtl"):
                continue
            hay = f"{novel.get('name', '')} {novel.get('slug', '')}".lower()
            if any(t in hay for t in terms):
                results.append(self._catalog_result(novel))
        return results

    # -- novel info ------------------------------------------------------ #

    def _category_slug_from_url(self, url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if not parts:
            return ""
        if parts[0] in ("category", "tag"):
            return _normalize_slug(unquote(parts[-1]))
        # Accept a page-style URL whose last segment matches a category slug.
        return _normalize_slug(unquote(parts[-1]))

    def _find_category(self, slug: str) -> Optional[Dict[str, Any]]:
        want = _normalize_slug(slug)
        if not want:
            return None
        for cat in self._fetch_categories():
            if _normalize_slug(str(cat.get("slug") or "")) == want:
                return cat
        return None

    def _extract_synopsis(self, lines: List[str]) -> str:
        synopsis: List[str] = []
        in_synopsis = False
        for line in lines:
            low = line.lower().strip()
            if not in_synopsis:
                if re.match(r"^(?:summary|synopsis)\b", low):
                    in_synopsis = True
                    rest = re.sub(
                        r"^(?:summary|synopsis)(?:\s+from\s+[^:]{0,40})?\s*:\s*",
                        "",
                        line,
                        flags=re.IGNORECASE,
                    ).strip()
                    if rest and not _META_LABEL_RE.match(rest):
                        synopsis.append(rest)
                continue

            if re.match(r"^(?:table\s+of\s+contents|chapter\s+list|\btoc\b|index)\b", low):
                break
            if re.match(r"^(?:chapter|ch\.?|part|episode)\s*\d", low):
                break
            if re.match(
                r"^(?:read\s+(?:chapter|here)|next\s+chapter|previous\s+chapter)\b",
                low,
            ):
                break
            if re.match(r"^(?:sequel|prequel|spin-?off)\s*:", low):
                continue
            if re.match(
                r"^(?:author|illustrator|status|genre|tags?|raws?|"
                r"original\s+title|alternate\s+title|translator|editor|"
                r"title|name|acronym|link\s+to\s+the\s+original)\s*:",
                low,
            ):
                # Keep translator commentary as part of synopsis.
                if low.startswith("translator") and "commentary" in low:
                    rest = re.sub(
                        r"^translator.?s?\s+commentary\s*:\s*",
                        "",
                        line,
                        flags=re.IGNORECASE,
                    ).strip()
                    if rest:
                        synopsis.append(rest)
                    continue
                break
            if re.match(
                r"^(?:summary\s+from\s+the\s+translator|translator.?s?\s+commentary)\b",
                low,
            ):
                rest = re.sub(
                    r"^(?:summary\s+from\s+the\s+translator|translator.?s?\s+commentary)\s*:\s*",
                    "",
                    line,
                    flags=re.IGNORECASE,
                ).strip()
                if rest:
                    synopsis.append(rest)
                continue
            if re.match(r"^summary\s+from\s+the\s+author\b", low):
                rest = re.sub(
                    r"^summary\s+from\s+the\s+author\s*:\s*",
                    "",
                    line,
                    flags=re.IGNORECASE,
                ).strip()
                if rest:
                    synopsis.append(rest)
                continue
            if _SEP_RE.match(line):
                continue
            if len(line) < 2:
                continue
            synopsis.append(line)

        while synopsis and _META_LABEL_RE.match(synopsis[-1].lower()):
            synopsis.pop()
        text = "\n".join(synopsis).strip()
        if len(text) > 4000:
            text = text[:4000].rsplit("\n", 1)[0].strip()
        return text

    def _is_dead_cover(self, url: str) -> bool:
        host = urlparse(url).netloc.lower().removeprefix("www.")
        if host == _HOST:
            return False
        # Only validate Photon CDN covers (the common dead-cover case).
        if not re.match(r"^i\d+\.wp\.com$", host):
            return False
        try:
            resp = self.scraper.head(url, timeout=10, allow_redirects=True)
            if resp.status_code == 405:
                return False
            if resp.status_code >= 400:
                return True
            ctype = (resp.headers.get("content-type") or "").lower()
            return bool(ctype) and not ctype.startswith("image/")
        except Exception:  # noqa: BLE001 -- cover validation is best-effort
            return False

    def _parse_index_page(self, page: Dict[str, Any], category_name: str) -> Dict[str, Any]:
        content = str(page.get("content") or "")
        if not content:
            return {}
        soup = self.scraper.make_soup(content)
        meta: Dict[str, Any] = {}

        for img in soup.select("img[src], img[data-src], img[data-orig-file]"):
            url = image_url(self, img)
            if not url:
                continue
            url = self.absolute_url(url)
            if not url or _is_bad_cover(url):
                continue
            url = _photon_url(url)
            if self._is_dead_cover(url):
                logger.info("Skipping dead/invalid cover: %s", url)
                continue
            meta["cover"] = url
            break

        lines = _text_lines(content)
        for line in lines:
            m = re.match(r"^author\s*:\s*(.+)$", line, re.IGNORECASE)
            if m and not meta.get("author"):
                author = m.group(1).strip()
                if 0 < len(author) <= 120:
                    meta["author"] = author
                continue
            m = re.match(r"^status\s*:\s*(.+)$", line, re.IGNORECASE)
            if m and not meta.get("status"):
                status = _parse_status(m.group(1))
                if status:
                    meta["status"] = status

        if not meta.get("author"):
            for line in lines[:8]:
                m = re.search(r"\bwritten by\s+([^.\n]{2,100}?)(?:\.|\s*$)", line)
                if m:
                    author = m.group(1).strip()
                    if 0 < len(author) <= 120 and not re.search(
                        r"\b(?:unknown|n/?a|none)\b", author, re.IGNORECASE
                    ):
                        meta["author"] = author
                        break

        synopsis = self._extract_synopsis(lines)
        if synopsis:
            meta["synopsis"] = synopsis

        if lines:
            first = lines[0]
            paren = re.search(r"\(([^()]{2,120})\)", first)
            if paren:
                alt = paren.group(1).strip()
                if (
                    alt
                    and _clean(category_name).lower() not in alt.lower()
                    and (
                        re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", alt) or len(alt) > 3
                    )
                ):
                    meta["alt_titles"] = [alt]

        return meta

    def _apply_meta(self, meta: Dict[str, Any], novel: Novel) -> None:
        if meta.get("author") and not novel.author:
            novel.author = str(meta["author"])
        if meta.get("cover") and not novel.cover_url:
            novel.cover_url = str(meta["cover"])
        if meta.get("synopsis") and not novel.synopsis:
            novel.synopsis = str(meta["synopsis"])
        if meta.get("status") and novel.status == NovelStatus.unknown.value:
            novel.status = str(meta["status"])
        if meta.get("alt_titles") and not novel.alternative_titles:
            novel.alternative_titles = list(meta["alt_titles"])

    def read_novel(self, novel: Novel) -> None:
        slug = self._category_slug_from_url(novel.url)
        if not slug:
            raise LNException(f"Unsupported arsbltranslations URL: {novel.url}")

        cat = self._find_category(slug)
        if not cat:
            raise LNException(f"No novel category found for: {novel.url}")

        cat_slug = str(cat.get("slug") or slug)
        cat_name = _clean(str(cat.get("name") or cat_slug))
        novel.title = cat_name
        novel_url = f"{self._home}category/{cat_slug}/"

        posts = self._fetch_category_posts(
            cat_slug,
            fields="ID,slug,URL,title,date,excerpt,content,categories,type,status,password",
        )

        chapters: List[Dict[str, Any]] = []
        seen_urls: Set[str] = set()
        for post in posts:
            if not self._is_chapter_post(post):
                if post.get("password"):
                    logger.warning(
                        "Skipping locked/password-protected post: %s",
                        post.get("URL") or post.get("slug"),
                    )
                else:
                    title = _clean(str(post.get("title") or ""))
                    if title:
                        logger.info("Skipping non-chapter post: %s", title)
                continue
            url = str(post.get("URL") or "").strip()
            if not url:
                continue
            norm = _norm_url(url)
            if not norm or norm in seen_urls:
                logger.warning("Skipping duplicate chapter URL: %s", url)
                continue
            seen_urls.add(norm)
            chapters.append(post)

        if not chapters:
            raise LNException(f"No readable chapters found for: {novel_url}")

        # Date order from API is the default; fix obvious out-of-order publishes
        # when every chapter title carries a unique chapter number.
        nums = [_extract_chapter_num(_clean(str(p.get("title") or ""))) for p in chapters]
        if nums and all(n is not None for n in nums) and len(set(nums)) == len(nums):
            date_order = [str(p.get("date") or "") for p in chapters]
            pairs = [(float(n), p) for n, p in zip(nums, chapters) if n is not None]
            num_order = [p for _, p in sorted(pairs, key=lambda x: x[0])]
            if [str(p.get("date") or "") for p in num_order] != date_order:
                logger.info(
                    "Reordered %d chapters by chapter number for %s",
                    len(chapters),
                    novel_url,
                )
                chapters = num_order

        if self._detect_mtl_posts(chapters):
            novel.is_mtl = True
            logger.warning("MTL marker detected for %s", novel_url)

        novel.status = NovelStatus.unknown.value
        page = self._fetch_page_by_slug(cat_slug)
        if isinstance(page, dict):
            meta = self._parse_index_page(page, cat_name)
            self._apply_meta(meta, novel)

        for i, post in enumerate(chapters, 1):
            url = str(post.get("URL") or "").strip()
            title = _clean(str(post.get("title") or "")) or f"Chapter {i}"
            title = _strip_novel_prefix(title, cat_name)
            if not title:
                title = f"Chapter {i}"
            novel.add_chapter(id=i, title=title, url=url)

        novel.add_volume(id=1, title="Chapters")

    # -- chapter download ------------------------------------------------ #

    def download_chapter(self, chapter: Chapter) -> None:
        url = chapter.url
        slug = _normalize_slug(_slug_of(url))
        try:
            data = self._fetch_post_by_slug(slug, "ID,slug,URL,title,content,type,status,password")
        except LNException:
            raise
        except Exception as e:
            msg = str(e).lower()
            if "403" in msg or "forbidden" in msg:
                raise LNException(f"Locked/password-protected chapter: {url}") from e
            logger.warning("Post slug fetch failed for %s: %s", url, e)
            data = None

        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"No chapter content found: {url}")

        if data.get("password"):
            raise LNException(f"Password-protected chapter: {url}")

        html = str(data.get("content") or "")
        if not html.strip():
            raise LNException(f"Empty chapter body: {url}")

        soup = self.scraper.make_soup(html)
        root = soup.body or soup
        self._clean_chapter_body(root)
        body = self.cleaner.extract_contents(root)
        if not body or not str(body).strip():
            raise LNException(f"Empty chapter body after cleaning: {url}")
        chapter.body = body

    def _clean_chapter_body(self, root: Any) -> None:
        # Remove WordPress/share/nav junk.
        for sel in [
            ".sharedaddy",
            ".wpcnt",
            ".jp-relatedposts",
            ".post-navigation",
            ".nav-links",
            "#jp-post-flair",
            ".wp-block-post-navigation-link",
            ".wp-block-buttons",
            ".wp-block-separator",
            "script",
            "style",
            "noscript",
            "iframe",
            "form",
        ]:
            for node in root.select(sel):
                node.decompose()

        # Remove empty paragraphs / separators.
        for p in list(root.find_all(["p", "div"])):
            text = " ".join(p.get_text(" ", strip=True).split())
            if not text and not p.find("img"):
                p.decompose()

        # Remove obvious nav/CTA text blocks.
        nav_re = re.compile(
            r"^(?:previous(?:\s+chapter)?|next(?:\s+chapter)?|index|toc|"
            r"table\s+of\s+contents|click\s+here\s+for\b.*|"
            r"chapter\s+list|home|back\s+to\s+top|sequel|announcements?)\s*"
            r"[>»<«\|/\\-]*\s*$",
            re.IGNORECASE,
        )
        # Also remove "Previous Chapter | Index | Next Chapter/Sequel" style lines.
        nav_combo_re = re.compile(
            r"(?:previous\s+chapter|next\s+chapter|index|table\s+of\s+contents|"
            r"\bsequel\b|\bhome\b|\btoc\b)",
            re.IGNORECASE,
        )
        nav_token_re = re.compile(
            r"previous\s+chapter|next\s+chapter|index|table\s+of\s+contents|"
            r"toc|home|sequel|chapter\s+list|back\s+to\s+top",
            re.IGNORECASE,
        )
        for node in list(root.find_all(["p", "div", "span", "a"])):
            # don't remove containers that have meaningful children beyond this text
            if node.find(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "img"]):
                continue
            text = " ".join(node.get_text(" ", strip=True).split())
            if not text:
                continue
            if nav_re.match(text):
                node.decompose()
                continue
            # A short line that is only nav links glued together.
            if len(text) <= 140 and nav_combo_re.search(text):
                rest = nav_token_re.sub("", text)
                rest = re.sub(r"[\s|>/«»<\\\-\[\]–—:()]+", "", rest)
                if not rest:
                    node.decompose()
                    continue

        # Remove promo/meta leak paragraphs (donation/contact/discord/refer-alts).
        for node in list(root.find_all(["p", "div", "span", "blockquote"])):
            if node.find(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "img"]):
                continue
            text = " ".join(node.get_text(" ", strip=True).split())
            if not text:
                continue
            if _PROMO_BLOCK_RE.search(text):
                node.decompose()
                continue

        # Remove WP block separators that are just visual.
        for hr in list(root.find_all("hr")):
            hr.decompose()
