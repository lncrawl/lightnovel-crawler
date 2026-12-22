"""Sugoi Translations (sugoitranslations.wordpress.com) — fan translations of
Japanese light/web novels (English), read through the public WordPress.com
REST API (``public-api.wordpress.com/rest/v1.1``). The blog host is served via
the public API to avoid scraper blocks.

Novels are WordPress post categories and chapters their posts, oldest first.
Index/meta posts (illustrations, synopses, no chapter body) are kept out of the
chapter list but used for cover/synopsis/metadata when available. Some posts
carry the novel name as title with the chapter marker only in the body; those
are still recognized as chapters. Off-site chapter hosts are never fetched.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Iterable
from urllib.parse import quote, unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import html_to_lines

logger = logging.getLogger(__name__)

_HOST = "sugoitranslations.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_SCAN_FIELDS = "ID,title,URL,slug,date,categories,type,content,password"
_CAT_FIELDS = "ID,name,slug,post_count,description"
_MAX_PAGES = 10
# Bump when the catalog shape changes.
_CATALOG_VERSION = 1
_MIN_CATALOG = 3
# A real chapter here is hundreds of words; illustration/meta stubs are tiny.
_MIN_WORDS = 200

_NON_NOVEL_CAT_RE = re.compile(
    r"^(?:uncategorized|announcements?|teasers?|one-?shots?|news|updates?)$",
    re.IGNORECASE,
)

# Chapter-like marker in a post title or in a leading content line.
_CHAPTER_MARK_RE = re.compile(
    r"\b(?:chapter|ch\.?\s*\d|prologue|epilogue|interlude|afterword|finale"
    r"|part\s+\d|side\s+story|extra\b)\b",
    re.IGNORECASE,
)

# Split a title into (novel prefix, chapter label) at the chapter marker.
_PREFIX_SPLIT_RE = re.compile(
    r"\s*[\u2013\u2014\-:]\s*"
    r"(?=(?:volume\s+\d+\s+)?(?:chapter|ch\.?\s*\d|prologue|epilogue|interlude"
    r"|afterword|finale|part\s+\d|side\s+story|extra\b))",
    re.IGNORECASE,
)

_ILLUSTRATION_OR_META_TITLE_RE = re.compile(
    r"\b(?:illustrations?|character\s+(?:arts?|pictures?|designs?)|artworks?)\b",
    re.IGNORECASE,
)
_SYNOPSIS_META_RE = re.compile(
    r"\b(?:synopsis|more\s+details|table\s+of\s+contents|toc)\b",
    re.IGNORECASE,
)

_BAD_COVER_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|cropped-|"
    r"kofi|ko-fi|buymeacoffee|buy-me-a-coffee|paypal|donat(?:e|ion)|"
    r"support-button|become-a-patron|patreon|discord-button|banner",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)

_SYN_START_RE = re.compile(
    r"^(?:synopsis|description|summary|story)\s*[:：]?\s*(.*)$",
    re.IGNORECASE,
)
_SYN_STOP_RE = re.compile(
    r"^(?:chapters?\b|table\s+of\s+contents|toc\b|contents\b|index\b|"
    r"links?\b|raws?\b|translation\b|release\s+schedule\b|notes?\b|"
    r"join\s+(?:my\s+)?discord|discord\b|ko-?fi\b|patreon\b|buy\s+me\s+a\s+coffee\b|"
    r"support\s+me\b|warning\b|rating\b|tags?\b|genre\b|author\b|status\b|"
    r"original\s+title\b|novelupdates\b|nu\s+link\b|alternative\s+names?\b|"
    r"associated\s+names?\b|volume\s+\d+\b)\s*[:：]?",
    re.IGNORECASE,
)
_META_LINE_RE = re.compile(
    r"^(?:raws?\s*[:：]?|author\s*[:：]|translator\s*[:：]|status\s*[:：]|"
    r"genre\s*[:：]|tags?\s*[:：]|rating\s*[:：]|chapters?\s*[:：]|"
    r"name\s*[:：]|title\s*[:：]|original\s+title\s*[:：]|alternative\s+names?\s*[:：]|"
    r"associated\s+names?\s*[:：]|source\s*[:：]|description\s+from\b|"
    r"novelupdates\s*[:：]?|nu\s*[:：]?|nu\s+link\s*[:：]?|"
    r"total\s+number\s+of\s+chapters\s*[:：]|"
    r"release\s+schedule\s*[:：]|artist\s*[:：]|illustrator\s*[:：]|"
    r"wn\s*[:：]|ln\s*[:：]|raw\s+link\s*[:：])",
    re.IGNORECASE,
)
_ALT_TITLE_RE = re.compile(
    r"^(?:alternative\s+names?|alt\.?\s*names?|associated\s+names?|"
    r"also\s+known\s+as|aka\b|other\s+names?|native\s+titles?|"
    r"original\s+(?:titles?|names?))\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)

# A leading content line that can serve as a chapter title fallback.
_CONTENT_TITLE_RE = re.compile(
    r"^(?:(?:volume\s+\d+[\s:.\-–—]*)?"
    r"(?:chapter|ch\.?\s*\d|prologue|epilogue|interlude|afterword|finale|"
    r"part\s+\d|side\s+story|extra\b).*)$",
    re.IGNORECASE,
)

_DISCORD_PROMO_RE = re.compile(
    r"discord\.(?:gg|com/invite)/|\bdiscord\s+server\s*:",
    re.IGNORECASE,
)
_SELF_REF_POST_RE = re.compile(
    r"\b(?:refer\s+(?:to\s+)?our\s+previous\s+post"
    r"|see\s+our\s+previous\s+post"
    r"|check\s+(?:out\s+)?our\s+previous\s+post)\b",
    re.IGNORECASE,
)
_RECRUITMENT_RE = re.compile(
    r"\b(?:"
    r"looking\s+for\s+(?:more\s+)?(?:[\w/,&+\s-]{0,80}?)"
    r"(?:translators?|editors?|cleaners?|redrawers?|proof[\s-]?readers?|typesetters?)"
    r"|(?:recruiting|hiring)\s+(?:[\w/,&+\s-]{0,60}?)"
    r"(?:translators?|editors?|cleaners?|redrawers?|proof[\s-]?readers?|typesetters?)"
    r"|if\s+(?:anybody|anyone)\s+is\s+interested\s+in\s+helping(?:\s+out)?\b"
    r")",
    re.IGNORECASE,
)

_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _is_promo_block(text: str) -> bool:
    if not text:
        return False
    return bool(
        _DISCORD_PROMO_RE.search(text)
        or _SELF_REF_POST_RE.search(text)
        or _RECRUITMENT_RE.search(text)
    )


def _is_metadata_junk_line(text: str) -> bool:
    # A standalone metadata field line leaked into a chapter body.
    if not text:
        return False
    if _ALT_TITLE_RE.match(text):
        return len(text) <= 500
    if _META_LINE_RE.match(text):
        return len(text) <= 300
    return False


def _clean(text: str) -> str:
    # Drop object replacement chars (WP image placeholders in titles) and normalize space.
    text = (text or "").replace("\ufffc", " ")
    return " ".join(unescape(text).split())


def _norm(text: str) -> str:
    text = _clean(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")
    text = re.sub(r"[‐‑‒–—―\-]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _url_path_slug(url: str) -> str:
    return unquote(urlparse(url or "").path).rstrip("/").rsplit("/", 1)[-1]


def _word_count(html: str) -> int:
    return len(re.sub(r"<[^>]+>", " ", unescape(html or "")).split())


def _img_url(src: str) -> str | None:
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
        return wp_photon_url(clean)
    return None


def _is_password(post: dict[str, Any]) -> bool:
    content = str(post.get("content") or "")
    return bool(post.get("password")) or "post-password-form" in content.lower()


def _title_of(item: dict[str, Any]) -> str:
    return _clean(str(item.get("title") or ""))


def _cat_slugs(post: dict[str, Any]) -> list[str]:
    cats = post.get("categories")
    if isinstance(cats, dict):
        return [
            str(c.get("slug") or "").lower()
            for c in cats.values()
            if isinstance(c, dict) and c.get("slug")
        ]
    if isinstance(cats, list):
        return [
            str(c.get("slug") or "").lower() for c in cats if isinstance(c, dict) and c.get("slug")
        ]
    return []


def _has_chapter_marker(title: str) -> bool:
    return bool(_CHAPTER_MARK_RE.search(title or ""))


def _is_illustration_or_meta_title(title: str) -> bool:
    return bool(
        _ILLUSTRATION_OR_META_TITLE_RE.search(title or "") or _SYNOPSIS_META_RE.search(title or "")
    )


def _strip_prefix(title: str, novel_title: str) -> str:
    """Remove the novel title prefix from a chapter title."""
    raw = _clean(title)
    if not raw:
        return ""
    # Prefer stripping the known novel title prefix literally.
    norm_title = _norm(novel_title)
    if norm_title:
        if _norm(raw) == norm_title:
            return ""
        pattern = re.compile(
            r"^\s*" + re.escape(novel_title.strip()) + r"[\s\u2013\u2014\-:]*",
            re.IGNORECASE,
        )
        m = pattern.match(raw)
        if m:
            rest = raw[m.end() :].strip()
            if rest:
                return rest
            return ""
        # Normalized-prefix fallback (handles minor punctuation differences).
        norm_raw = _norm(raw)
        if norm_raw.startswith(norm_title):
            # Approximate cut: drop chars until the normalized prefix is consumed.
            cut = 0
            consumed = 0
            while cut < len(raw) and consumed < len(norm_title):
                chunk = _norm(raw[: cut + 1])
                consumed = len(chunk)
                cut += 1
            rest = raw[cut:].strip(" \u2013\u2014:-")
            if rest:
                return rest
            return ""
    m = _PREFIX_SPLIT_RE.search(raw)
    if m:
        rest = raw[m.end() :].strip()
        if rest:
            return rest
    m2 = _CHAPTER_MARK_RE.search(raw)
    if m2:
        start = m2.start()
        vol = re.search(r"\bvolume\s+\d+\s*$", raw[:start], re.IGNORECASE)
        if vol:
            start = vol.start()
        rest = raw[start:].strip(" -\u2013\u2014:")
        if rest:
            return rest
    return raw


def _content_title_fallback(content: str) -> str:
    """Pick a short chapter-like heading from the first content lines."""
    for line in html_to_lines(content)[:12]:
        if len(line) > 120:
            continue
        if _CONTENT_TITLE_RE.match(line):
            return line
    return ""


class SugoiTranslationsCrawler(CrawlerTemplate):
    can_search = True
    base_url = ["https://sugoitranslations.wordpress.com/"]
    language = "en"

    def initialize(self) -> None:
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._categories_cache: list[dict[str, Any]] | None = None
        self._all_posts_cache: list[dict[str, Any]] | None = None
        self._bodies: dict[str, str] = {}
        self._post_ids: dict[str, int] = {}

    # -- API ------------------------------------------------------------- #

    def _get_json_api(self, path: str) -> Any:
        return self.scraper.get_json(_API + path)

    def _fetch_categories(self) -> list[dict[str, Any]]:
        if self._categories_cache is None:
            data = self._get_json_api(f"/categories/?number=100&fields={_CAT_FIELDS}")
            cats = data.get("categories") if isinstance(data, dict) else None
            if not isinstance(cats, list):
                raise LNException(f"No categories returned by {self.base_url[0]}")
            self._categories_cache = [c for c in cats if isinstance(c, dict)]
            if not self._categories_cache:
                raise LNException(f"Empty category list on {self.base_url[0]}")
        return self._categories_cache

    def _fetch_all_posts(self) -> list[dict[str, Any]]:
        if self._all_posts_cache is not None:
            return self._all_posts_cache
        posts: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        data: Any = None
        for page_no in range(1, _MAX_PAGES + 1):
            data = self._get_json_api(
                f"/posts/?number=100&page={page_no}&order=ASC&fields={_SCAN_FIELDS}"
            )
            batch = data.get("posts") if isinstance(data, dict) else None
            if not batch:
                if page_no == 1:
                    raise LNException(f"No posts returned by {self.base_url[0]}")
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
            found = int((data or {}).get("found") or 0)
            if len(posts) < found:
                raise LNException(
                    f"Post listing hit the cap ({len(posts)}/{found} posts); "
                    "catalog may be incomplete"
                )
        if not posts:
            raise LNException(f"No posts found on {self.base_url[0]}")
        self._all_posts_cache = posts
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
    def _is_chapter_post(post: dict[str, Any]) -> bool:
        title = _title_of(post)
        if not title:
            return False
        if _is_illustration_or_meta_title(title) and not _has_chapter_marker(title):
            return False
        wc = _word_count(str(post.get("content") or ""))
        if _has_chapter_marker(title):
            return wc >= 50
        return wc >= _MIN_WORDS

    @staticmethod
    def _is_meta_post(post: dict[str, Any]) -> bool:
        """A non-chapter post that may carry cover/synopsis/metadata."""
        title = _title_of(post)
        if not title:
            return False
        if _is_password(post):
            return False
        if _has_chapter_marker(title):
            return False
        wc = _word_count(str(post.get("content") or ""))
        # Illustration / synopsis / details posts, or very short stubs.
        if _is_illustration_or_meta_title(title):
            return True
        return wc < _MIN_WORDS

    def _category_by_slug(self, slug: str) -> dict[str, Any] | None:
        want = slug.lower()
        for cat in self._fetch_categories():
            if str(cat.get("slug") or "").lower() == want:
                return cat
        return None

    def _posts_for_category(
        self, cat_slug: str, posts: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        want = cat_slug.lower()
        out: list[dict[str, Any]] = []
        for post in posts:
            if want in _cat_slugs(post):
                out.append(post)
        return out

    def _chapter_posts_for_category(
        self, cat_slug: str, posts: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        out = [p for p in self._posts_for_category(cat_slug, posts) if self._is_chapter_post(p)]
        out.sort(key=lambda p: (str(p.get("date") or ""), int(p.get("ID") or 0)))
        return out

    def _meta_posts_for_category(
        self, cat_slug: str, posts: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        out = [p for p in self._posts_for_category(cat_slug, posts) if self._is_meta_post(p)]

        # Prefer posts with synopsis/illustration markers, then stable order.
        def score(p: dict[str, Any]) -> tuple[int, int]:
            title = _title_of(p)
            s = 0
            if _SYNOPSIS_META_RE.search(title):
                s += 2
            if _ILLUSTRATION_OR_META_TITLE_RE.search(title):
                s += 1
            return (-s, int(p.get("ID") or 0))

        out.sort(key=score)
        return out

    # -- metadata -------------------------------------------------------- #

    @staticmethod
    def _common_title_prefix(posts: list[dict[str, Any]]) -> str:
        titles = [_title_of(p) for p in posts if _has_chapter_marker(_title_of(p))]
        if not titles:
            return ""
        prefixes: list[str] = []
        for title in titles:
            raw = _clean(title)
            m2 = _CHAPTER_MARK_RE.search(raw)
            if m2:
                before = raw[: m2.start()]
                sep = re.search(r"[\s\u2013\u2014\-:]+$", before)
                cut = before[: sep.start()] if sep else before
                prefixes.append(cut.strip(" \u2013\u2014-:"))
            else:
                prefixes.append(raw.strip(" \u2013\u2014-:"))
        if not prefixes:
            return ""
        prefix = prefixes[0]
        for p in prefixes[1:]:
            i = 0
            limit = min(len(prefix), len(p))
            while i < limit and prefix[i] == p[i]:
                i += 1
            prefix = prefix[:i]
        prefix = re.sub(r"[\s\u2013\u2014\-:]+$", "", prefix).strip(" \u2013\u2014-:")
        return prefix if len(prefix) >= 4 else ""

    def _novel_title_for_category(
        self, cat: dict[str, Any], cat_posts: list[dict[str, Any]]
    ) -> str:
        chapters = [p for p in cat_posts if self._is_chapter_post(p)]
        prefix = self._common_title_prefix(chapters)
        if prefix:
            # Prefer a fuller no-chapter-marker title when the prefix is only a
            # short stem of it (e.g. "ImoKano" vs the full novel name).
            for post in chapters:
                title = _title_of(post)
                if not title or _has_chapter_marker(title) or _is_illustration_or_meta_title(title):
                    continue
                cleaned = re.sub(
                    r"[\s\u2013\u2014\-:]*\bvolume\s+\d+\s*$",
                    "",
                    title,
                    flags=re.IGNORECASE,
                ).strip(" \u2013\u2014-:")
                if len(cleaned) > len(prefix) + 3 and _norm(cleaned).startswith(_norm(prefix)):
                    return cleaned
            return prefix

        # No chapter-marker prefix: prefer a non-illustration post title that
        # looks like the novel name (common for single-chapter entries).
        for post in chapters:
            title = _title_of(post)
            if not title or _has_chapter_marker(title):
                continue
            if _is_illustration_or_meta_title(title):
                continue
            # Strip a trailing bare volume marker.
            cleaned = re.sub(
                r"[\s\u2013\u2014\-:]*\bvolume\s+\d+\s*$",
                "",
                title,
                flags=re.IGNORECASE,
            ).strip(" \u2013\u2014-:")
            if len(cleaned) >= 4:
                return cleaned

        # Last resort: category name.
        name = _clean(str(cat.get("name") or ""))
        return name

    def _extract_synopsis(self, content: str) -> str:
        if not content:
            return ""
        lines = html_to_lines(content)
        if not lines:
            return ""
        start = 0
        found = False
        for i, line in enumerate(lines):
            m = _SYN_START_RE.match(line)
            if m:
                found = True
                rest = (m.group(1) or "").strip()
                if rest and not re.fullmatch(r"\([^)]{0,80}\)", rest):
                    lines[i] = rest
                    start = i
                else:
                    start = i + 1
                break
        if not found:
            return ""

        out: list[str] = []
        for line in lines[start:]:
            if _SYN_STOP_RE.match(line) and out:
                break
            if _CHAPTER_MARK_RE.search(line) and len(line) < 160 and out:
                break
            if _META_LINE_RE.match(line):
                if not out:
                    continue
                break
            if line.strip().casefold() in {
                "raws",
                "raw",
                "raw link",
                "wn",
                "ln",
                "nu",
                "here",
            }:
                continue
            if re.fullmatch(r"\([^)]{0,120}\)", line.strip()):
                continue
            out.append(line)
            if sum(len(x) for x in out) > 4000:
                break
        while out and (
            not out[0]
            or _META_LINE_RE.match(out[0])
            or re.fullmatch(r"\([^)]{0,120}\)", out[0].strip())
        ):
            out.pop(0)
        return "\n\n".join(out).strip()[:4000]

    def _extract_cover(self, *contents: str) -> str | None:
        for content in contents:
            if not content:
                continue
            soup = self.scraper.make_soup(content)
            for img in soup.find_all("img"):
                src = str(
                    img.get("data-src")
                    or img.get("data-orig-file")
                    or img.get("data-lazy-src")
                    or img.get("src")
                    or ""
                )
                url = _img_url(src)
                if url:
                    return url
        return None

    def _extract_author(self, *contents: str) -> str | None:
        for content in contents:
            if not content:
                continue
            for line in html_to_lines(content):
                m = re.match(r"^Author\s*[:：]\s*(.+)$", line, re.IGNORECASE)
                if m:
                    author = _clean(m.group(1))
                    if author and author.casefold() not in {
                        "n/a",
                        "unknown",
                        "-",
                        "?",
                        "none",
                        "null",
                    }:
                        return author
        return None

    def _extract_alternative_titles(self, *contents: str, novel_title: str = "") -> list[str]:
        novel_norm = _norm(novel_title) if novel_title else ""
        out: list[str] = []
        seen: set[str] = set()
        for content in contents:
            if not content:
                continue
            for line in html_to_lines(content):
                m = _ALT_TITLE_RE.match(line)
                if not m:
                    continue
                raw = _clean(m.group(1))
                if not raw or raw.casefold() in {
                    "n/a",
                    "unknown",
                    "-",
                    "?",
                    "none",
                    "null",
                }:
                    continue
                parts = re.split(r"\s*[;|]\s*|\s+/\s+", raw)
                for part in parts:
                    val = part.strip(" \t-–—:;|/")
                    if not val or val.casefold() in {
                        "n/a",
                        "unknown",
                        "-",
                        "?",
                        "none",
                        "null",
                    }:
                        continue
                    norm = _norm(val)
                    if not norm or (novel_norm and norm == novel_norm):
                        continue
                    if norm in seen:
                        continue
                    seen.add(norm)
                    out.append(val)
        return out

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        cats = self._fetch_categories()
        posts = self._fetch_all_posts()
        if not cats:
            raise LNException(f"No categories found on {self.base_url[0]}")
        if not posts:
            raise LNException(f"No posts found on {self.base_url[0]}")
        novels: list[dict[str, Any]] = []
        for cat in cats:
            if not self._is_novel_category(cat):
                continue
            cat_slug = str(cat.get("slug") or "").lower()
            chapters = self._chapter_posts_for_category(cat_slug, posts)
            if not chapters:
                continue
            title = self._novel_title_for_category(cat, self._posts_for_category(cat_slug, posts))
            novels.append(
                {
                    "title": title,
                    "slug": cat_slug,
                    "url": f"{self.base_url[0]}category/{cat_slug}/",
                    "chapters": len(chapters),
                }
            )
        novels.sort(key=lambda r: str(r["title"]).casefold())
        if len(novels) < _MIN_CATALOG:
            raise LNException(
                f"Only {len(novels)} novel(s) found on {self.base_url[0]}; refusing partial catalog"
            )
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

    def search(self, query: str) -> Iterable[SearchResult]:
        q = _norm(query)
        if not q:
            return []
        terms = [t for t in q.split() if t]
        if not terms:
            return []
        return [r for r in self._catalog_results() if all(t in _norm(r.title) for t in terms)][:50]

    def _resolve_category_slug(self, url: str) -> str:
        path = unquote(urlparse(url or "").path).strip("/")
        m = re.match(r"^category/([^/]+)", path, re.IGNORECASE)
        if m:
            return m.group(1).lower()

        # /YYYY/MM/DD/<post-slug>/ -> map to the post's novel category.
        m = re.match(r"^\d{4}/\d{2}/\d{2}/([^/]+)", path)
        if m:
            post_slug = m.group(1).lower()
            posts = self._fetch_all_posts()
            novel_cats = {
                str(c.get("slug") or "").lower()
                for c in self._fetch_categories()
                if self._is_novel_category(c)
            }
            for post in posts:
                if str(post.get("slug") or "").lower() != post_slug:
                    continue
                for slug in _cat_slugs(post):
                    if slug in novel_cats:
                        return slug
                break
            raise LNException(f"No novel category for post URL: {url}")

        slug = path.rsplit("/", 1)[-1].lower() if path else ""
        if slug:
            cat = self._category_by_slug(slug)
            if cat and self._is_novel_category(cat):
                return slug
        raise LNException(f"No novel category in URL: {url}")

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        cat_slug = self._resolve_category_slug(self._novel_url)
        cat = self._category_by_slug(cat_slug)
        if not cat or not self._is_novel_category(cat):
            raise LNException(f"No novel category for {self._novel_url}")

        posts = self._fetch_all_posts()
        cat_posts = self._posts_for_category(cat_slug, posts)
        chapters = [p for p in cat_posts if self._is_chapter_post(p)]
        chapters.sort(key=lambda p: (str(p.get("date") or ""), int(p.get("ID") or 0)))

        if not chapters:
            raise LNException(f"No readable chapter posts for {self._novel_url}")

        meta_posts = self._meta_posts_for_category(cat_slug, posts)

        novel_title = self._novel_title_for_category(cat, cat_posts)
        self._novel.title = novel_title

        meta_contents = [str(p.get("content") or "") for p in meta_posts]
        chapter_contents = [str(p.get("content") or "") for p in chapters]

        synopsis = ""
        for content in meta_contents:
            synopsis = self._extract_synopsis(content)
            if synopsis:
                break
        if synopsis:
            self._novel.synopsis = synopsis

        cover = self._extract_cover(*(meta_contents + chapter_contents))
        if cover:
            self._novel.cover_url = cover

        author = self._extract_author(*(meta_contents + chapter_contents))
        if author:
            self._novel.author = author

        alternative_titles = self._extract_alternative_titles(
            *(meta_contents + chapter_contents), novel_title=novel_title
        )
        if alternative_titles:
            self._novel.alternative_titles = alternative_titles

        # Stabilize URL to the category URL.
        self._novel_url = f"{self.base_url[0]}category/{cat_slug}/"
        novel.url = self._novel_url

        self._bodies = {}
        self._post_ids = {}
        seen: set[str] = set()
        locked = 0
        skipped_empty = 0
        for post in chapters:
            url = str(post.get("URL") or "").strip()
            if not url:
                continue
            # Dedupe with case-insensitive percent-encoding normalization.
            url_key = unquote(urlparse(url).path).rstrip("/").casefold()
            if not url_key or url_key in seen:
                continue
            seen.add(url_key)
            if _is_password(post):
                locked += 1
                logger.info("Skipped locked chapter: %s", url)
                continue
            content = str(post.get("content") or "").strip()
            if not content:
                skipped_empty += 1
                logger.info("Skipped empty chapter body: %s", url)
                continue
            title = _strip_prefix(_title_of(post), novel_title)
            content_heading = _content_title_fallback(content)
            if not title:
                title = content_heading
            elif not _has_chapter_marker(title) and content_heading:
                # Title looks like a novel name / non-chapter label; prefer the
                # chapter heading found in the content.
                title = content_heading
            if not title:
                title = f"Chapter {len(self._novel.chapters) + 1}"
            self._bodies[url] = content
            pid = post.get("ID")
            if isinstance(pid, int):
                self._post_ids[url] = pid
            self._novel.chapters.append(
                Chapter(id=len(self._novel.chapters) + 1, url=url, title=title, volume=1)
            )

        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self._novel_url)
        if skipped_empty:
            logger.info("Skipped %d empty chapter(s) of %s", skipped_empty, self._novel_url)
        if not self._novel.chapters:
            raise LNException(f"No readable chapter posts for {self._novel_url}")

        self._novel.volumes = [Volume(id=1, title="Chapters")]

    # -- chapters -------------------------------------------------------- #

    def _fetch_post_by_id(self, post_id: int) -> dict[str, Any]:
        data = self._get_json_api(f"/posts/{post_id}?fields=ID,title,URL,content,password,slug")
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Chapter post not found (id={post_id})")
        return data

    def _fetch_post_by_slug(self, slug: str) -> dict[str, Any]:
        data = self._get_json_api(
            f"/posts/slug:{quote(slug, safe='')}?fields=ID,title,URL,content,password,slug"
        )
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Chapter post not found (slug={slug})")
        return data

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        html = getattr(self, "_bodies", {}).pop(chapter.url, "")
        if not html:
            pid = getattr(self, "_post_ids", {}).get(chapter.url)
            if isinstance(pid, int):
                data = self._fetch_post_by_id(pid)
            else:
                slug = _url_path_slug(chapter.url or "")
                if not slug:
                    raise LNException(f"No chapter slug in URL: {chapter.url}")
                data = self._fetch_post_by_slug(slug)
            if _is_password(data):
                raise LNException(f"Password-protected chapter: {chapter.url}")
            html = str(data.get("content") or "")

        if _is_password({"content": html, "password": ""}):
            # Detect WP.com password form in body content.
            raise LNException(f"Password-protected chapter: {chapter.url}")

        soup = self.scraper.make_soup(html)
        body = soup.body or soup

        # Generic WP.com junk.
        for junk in body.select(
            ".sharedaddy, .jp-relatedposts, .wpcnt, #jp-post-flair, "
            ".wp-block-buttons, .wp-block-jetpack-subscriptions, "
            ".wp-block-post-navigation-link, nav"
        ):
            junk.decompose()

        # Nav-only paragraphs/links (Previous/Next).
        nav_re = re.compile(
            r"^(?:[<«\[]+\s*)?(?:previous|prev|next|older|newer)(?:\s+chapter)?"
            r"(?:\s*[|/»>\]]+\s*(?:previous|prev|next|older|newer)(?:\s+chapter)?)*"
            r"(?:\s*[>»\]]+)?\s*$",
            re.IGNORECASE,
        )
        for el in list(body.find_all(["p", "div", "span"])):
            t = _clean(el.get_text(" ", strip=True))
            if t and nav_re.match(t):
                el.decompose()

        # Promo/metadata blocks leaked into chapter bodies (WP fan-translation
        # boilerplate): discord invites, recruitment/self-promo, self-referential
        # "previous post" links, and standalone metadata lines (e.g. alt names).
        for el in list(body.find_all(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6"])):
            t = _clean(el.get_text(" ", strip=True))
            if not t:
                continue
            if el.name == "div" and el.find(
                ["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote"]
            ):
                continue
            if _is_promo_block(t) or _is_metadata_junk_line(t):
                el.decompose()

        return self.cleaner.extract_contents(body)
