"""Do Novels Dream Of Better Translations (donovelsdreamofbettertranslations.wordpress.com)

Fan translations of Japanese web/light novels, read through the public
WordPress.com REST API (``public-api.wordpress.com/rest/v1.1``). The blog host
itself may 403 the scraper, so all traffic goes to the public API.

Novels are WordPress post categories and chapters their posts, oldest first.
Index/meta posts (no chapter marker) and off-site stub posts are skipped.
Some chapters are misfiled under "Teaser"/"Uncategorized" rather than the
novel's own category; they are matched back to the novel by normalized title
prefix.

Mixed MTL: some novels declare MTL (e.g. "mostly google translate") in chapter
notes. Those novels are marked ``has_mtl`` and excluded from search/browse.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


def squash_html_text(text: Any) -> str:
    return " ".join(unescape(text or "").split())


def html_to_lines(html: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|ul|ol|tr|blockquote)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    return [line for x in unescape(text).split("\n") if (line := " ".join(x.split()))]


def wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    m = re.match(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$", clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


_HOST = "donovelsdreamofbettertranslations.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_SCAN_FIELDS = "ID,title,URL,slug,date,categories,type,content,password"
_CAT_FIELDS = "ID,name,slug,post_count,description"
_MAX_PAGES = 10
# Part of the catalog cache key: bump it when the catalog shape changes.
_MIN_CATALOG = 3
# A real chapter here is hundreds of words; off-site stubs/index blurbs are tiny.
_MIN_WORDS = 300

_NON_NOVEL_CAT_RE = re.compile(
    r"^(?:uncategorized|announcements?|teaser|one-?shot)$", re.IGNORECASE
)

# Chapter-like marker in a post title (used to separate chapters from index/meta).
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

_MTL_RE = re.compile(
    r"\b(?:MTL|machine[\s-]*translat(?:ed|ion)?|google\s+translat(?:e|ion)|"
    r"edited\s+MTL|AI[\s-]*translat(?:ed|ion)?)\b",
    re.IGNORECASE,
)

_BAD_COVER_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|cropped-|"
    r"kofi|ko-fi|buymeacoffee|buy-me-a-coffee|paypalobjects|donat(?:e|ion)|"
    r"support-button|become-a-patron",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)

_SYN_START_RE = re.compile(
    r"^(?:synopsis|description|summary)(?:\s*[:：]\s*(.*)|\s*)$",
    re.IGNORECASE,
)
_SYN_STOP_RE = re.compile(
    r"^(?:chapters?\b|table\s+of\s+contents|toc\b|contents\b|index\b|"
    r"links?\b|raws?\b|translation\b|release\s+schedule\b|notes?\b|"
    r"join\s+my\s+discord|discord\b|ko-?fi\b|patreon\b|buy\s+me\s+a\s+coffee\b|"
    r"support\s+me\b|warning\b|rating\b|tags?\b|genre\b|author\b|status\b|"
    r"original\s+title\b|novelupdates\b|nu\s+link\b)\s*[:：]?",
    re.IGNORECASE,
)
_META_LINE_RE = re.compile(
    r"^(?:raws?\s*[:：]?|author\s*[:：]|translator\s*[:：]|status\s*[:：]|"
    r"genre\s*[:：]|tags?\s*[:：]|rating\s*[:：]|chapters?\s*[:：]|"
    r"name\s*[:：]|title\s*[:：]|original\s+title\s*[:：]|alternative\s+names?\s*[:：]|"
    r"associated\s+names?\s*[:：]|source\s*[:：]|description\s+from\b|"
    r"novelupdates\s*[:：]?|nu\s*[:：]?|nu\s+link\s*[:：]?|"
    r"total\s+number\s+of\s+chapters\s*[:：]|"
    r"release\s+schedule\s*[:：]|artist\s*[:：]|"
    r"wn\s*[:：]|ln\s*[:：]|raw\s+link\s*[:：])",
    re.IGNORECASE,
)

_ALT_TITLE_RE = re.compile(
    r"^(?:alternative\s+names?|alt\.?\s*names?|associated\s+names?|"
    r"also\s+known\s+as|aka\b|other\s+names?|native\s+titles?|"
    r"original\s+(?:titles?|names?))\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
# Lines that mark the start of a TOC / chapter list inside an index post.
_TOC_STOP_LINE_RE = re.compile(
    r"^(?:table\s+of\s+contents|toc|chapter\s+list|index)\s*[:：]?$",
    re.IGNORECASE,
)


def _norm(text: str) -> str:
    text = squash_html_text(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = re.sub(r"[‐‑‒–—―\-]+", " ", text)
    # Fold common English contractions so "I'm"/"I am", "isn't"/"is not" compare equal.
    text = re.sub(r"\bcan't\b", "cannot", text)
    text = re.sub(r"\bwon't\b", "will not", text)
    text = re.sub(r"\bshan't\b", "shall not", text)
    text = re.sub(r"n't\b", " not", text)
    text = re.sub(r"\bi'm\b", "i am", text)
    text = re.sub(r"\blet's\b", "let us", text)
    text = re.sub(r"'re\b", " are", text)
    text = re.sub(r"'ve\b", " have", text)
    text = re.sub(r"'ll\b", " will", text)
    text = re.sub(r"\bcan\s+not\b", "cannot", text)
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
    return bool(post.get("password")) or "post-password-form" in content


def _title_of(item: dict[str, Any]) -> str:
    return squash_html_text(str(item.get("title") or ""))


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


def _title_prefix(title: str) -> str:
    """Novel-name prefix before the chapter marker (normalized for matching)."""
    t = squash_html_text(title)
    m = _PREFIX_SPLIT_RE.search(t)
    if m:
        t = t[: m.start()]
    else:
        # Fall back: strip a trailing chapter marker block.
        m2 = _CHAPTER_MARK_RE.search(t)
        if m2:
            # cut at a separator before the marker if present
            before = t[: m2.start()]
            sep = re.search(r"[\u2013\u2014\-:]\s*$", before)
            t = before[: sep.start()] if sep else before
    t = re.sub(r"[\s\u2013\u2014\-:]+$", "", t).strip()
    return _norm(t)


def _strip_prefix(title: str, novel_title: str) -> str:
    """Remove the novel title prefix from a chapter title."""
    raw = squash_html_text(title)
    if not raw:
        return ""
    # Try splitting at the chapter marker separator.
    m = _PREFIX_SPLIT_RE.search(raw)
    if m:
        rest = raw[m.end() :].strip()
        if rest:
            return rest
    # Try normalized prefix match.
    norm_title = _norm(novel_title)
    norm_raw = _norm(raw)
    if norm_title and norm_raw.startswith(norm_title):
        # Map back approximately by stripping the same number of words? Easier:
        # drop the prefix by length in the normalized form is unreliable.
        # Instead strip by trying to locate the marker.
        pass
    # Fallback: drop everything before the chapter marker.
    m2 = _CHAPTER_MARK_RE.search(raw)
    if m2:
        # include the marker itself
        start = m2.start()
        # but keep "Volume N Chapter M" together if present
        vol = re.search(r"\bvolume\s+\d+\s*$", raw[:start], re.IGNORECASE)
        if vol:
            start = vol.start()
        rest = raw[start:].strip(" -\u2013\u2014:")
        if rest:
            return rest
    return raw


def _is_index_post(post: dict[str, Any]) -> bool:
    """A TOC/synopsis/meta post, not a chapter."""
    title = _title_of(post)
    if not title:
        return True
    # Explicit index/meta markers.
    if re.search(
        r"(?:\b(?:table\s+of\s+contents|character\s+intro(?:duction)?|"
        r"characters?\s*$)\b|\[(?:wn|ln)\]|\((?:wn|ln)\)\s*$)",
        title,
        re.IGNORECASE,
    ):
        return True
    # No chapter marker => index/about/meta post (chapters on this site always have one).
    return not _has_chapter_marker(title)


def _is_offsite_stub(post: dict[str, Any]) -> bool:
    """A post that only points to off-site content (no real on-site chapter)."""
    content = str(post.get("content") or "")
    if _word_count(content) >= _MIN_WORDS:
        return False
    # Short post that links to a different host as its main content.
    hosts = set()
    for href in re.findall(r"""href\s*=\s*["']([^"']+)["']""", content, re.IGNORECASE):
        try:
            host = (urlparse(href).hostname or "").lower()
        except ValueError:
            continue
        if host and host not in {_HOST, "www." + _HOST}:
            hosts.add(host)
    return bool(hosts)


class DoNovelsDreamOfBetterTranslationsCrawler(CrawlerTemplate):
    base_url = ["https://donovelsdreamofbettertranslations.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._categories_cache: list[dict[str, Any]] | None = None
        self._all_posts_cache: list[dict[str, Any]] | None = None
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

    def _fetch_all_posts(self) -> list[dict[str, Any]]:
        if self._all_posts_cache is not None:
            return self._all_posts_cache
        posts: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        for page_no in range(1, _MAX_PAGES + 1):
            data = self._get_json_api(
                f"/posts/?number=100&page={page_no}&order=ASC&fields={_SCAN_FIELDS}"
            )
            batch = data.get("posts") if isinstance(data, dict) else None
            if not batch:
                if page_no == 1:
                    raise LNException(f"No posts returned by {self.scraper.origin}")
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
            raise LNException(
                f"Post listing hit the cap ({len(posts)} posts); catalog may be incomplete"
            )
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
    def _is_real_chapter(post: dict[str, Any]) -> bool:
        if _is_password(post):
            return False
        if _is_index_post(post):
            return False
        if _is_offsite_stub(post):
            return False
        return _word_count(str(post.get("content") or "")) >= _MIN_WORDS

    def _category_by_slug(self, slug: str) -> dict[str, Any] | None:
        want = slug.lower()
        for cat in self._fetch_categories():
            if str(cat.get("slug") or "").lower() == want:
                return cat
        return None

    def _novel_category_slugs(self) -> set[str]:
        return {
            str(c.get("slug") or "").lower()
            for c in self._fetch_categories()
            if self._is_novel_category(c)
        }

    def _posts_for_category(
        self, cat_slug: str, posts: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Posts belonging to this novel: direct members + orphan teaser/uncategorized
        posts whose title prefix matches this novel's dominant prefix."""
        want = cat_slug.lower()
        novel_cats = self._novel_category_slugs()
        direct: list[dict[str, Any]] = []
        for post in posts:
            slugs = _cat_slugs(post)
            if want in slugs:
                direct.append(post)

        # Dominant normalized title prefix from direct chapter posts.
        prefixes: dict[str, int] = {}
        for post in direct:
            if not _has_chapter_marker(_title_of(post)):
                continue
            pfx = _title_prefix(_title_of(post))
            if pfx:
                prefixes[pfx] = prefixes.get(pfx, 0) + 1
        if not prefixes:
            return direct
        best_prefix = max(prefixes, key=lambda k: (prefixes[k], len(k)))

        direct_ids = {p.get("ID") for p in direct}
        matched: list[dict[str, Any]] = list(direct)
        for post in posts:
            if post.get("ID") in direct_ids:
                continue
            post_slugs = set(_cat_slugs(post))
            # Only adopt posts not claimed by another real novel category.
            if post_slugs & (novel_cats - {want}):
                continue
            # Only adopt orphans filed under teaser/uncategorized.
            if not (post_slugs & {"teaser", "uncategorized"}):
                continue
            title = _title_of(post)
            if not _has_chapter_marker(title):
                continue
            pfx = _title_prefix(title)
            if not pfx:
                continue
            if pfx == best_prefix or best_prefix.startswith(pfx) or pfx.startswith(best_prefix):
                # Require a meaningful overlap (avoid very short accidental matches).
                shorter = min(len(best_prefix), len(pfx))
                if shorter >= 8:
                    matched.append(post)
        return matched

    def _chapter_posts_for_category(
        self, cat_slug: str, posts: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        out = [p for p in self._posts_for_category(cat_slug, posts) if self._is_real_chapter(p)]
        # Sort by date then ID (oldest first = reading order).
        out.sort(key=lambda p: (str(p.get("date") or ""), int(p.get("ID") or 0)))
        return out

    def _is_mtl_novel(self, posts: list[dict[str, Any]]) -> bool:
        for post in posts:
            content = str(post.get("content") or "")
            text = " ".join(html_to_lines(content))
            if _MTL_RE.search(text):
                return True
        return False

    def _novel_title_for_category(self, cat: dict[str, Any], posts: list[dict[str, Any]]) -> str:
        # Prefer the index post's title (full novel title) over the short category name.
        index = self._index_post_for_category(cat, posts)
        if index:
            title = _title_of(index)
            # Strip trailing "(WN)" / "[WN]" markers.
            title = re.sub(r"\s*[\(\[]\s*(?:WN|LN)\s*[\)\]]\s*$", "", title).strip()
            if title:
                return title
        # Fall back to common chapter title prefix.
        chapters = self._chapter_posts_for_category(str(cat.get("slug") or ""), posts)
        prefix = self._common_title_prefix(chapters)
        if prefix:
            return prefix
        return squash_html_text(str(cat.get("name") or ""))

    @staticmethod
    def _common_title_prefix(posts: list[dict[str, Any]]) -> str:
        titles = [_title_of(p) for p in posts if _has_chapter_marker(_title_of(p))]
        if not titles:
            return ""
        # Use the raw (non-normalized) prefix from the first title, trimmed.
        first = squash_html_text(titles[0])
        m = _PREFIX_SPLIT_RE.search(first)
        if m:
            return first[: m.start()].strip(" \u2013\u2014-:")
        # Fallback: longest common prefix across titles.
        raw = [squash_html_text(t) for t in titles]
        prefix = raw[0]
        for t in raw[1:]:
            i = 0
            while i < len(prefix) and i < len(t) and prefix[i] == t[i]:
                i += 1
            prefix = prefix[:i]
        prefix = re.sub(r"[\s\u2013\u2014\-:]+$", "", prefix).strip()
        # Only accept if it still looks like a real name.
        return prefix if len(prefix) >= 4 else ""

    def _index_post_for_category(
        self, cat: dict[str, Any], posts: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        cat_slug = str(cat.get("slug") or "").lower()
        # Direct posts in this category that look like index posts.
        candidates: list[dict[str, Any]] = []
        for post in posts:
            slugs = _cat_slugs(post)
            if cat_slug not in slugs:
                continue
            # Announcements/posts cross-tagged into novel cats are not index pages.
            if "announcements" in slugs:
                continue
            title = _title_of(post)
            if _has_chapter_marker(title):
                continue
            # Skip obvious non-index junk.
            if _word_count(str(post.get("content") or "")) < 30:
                continue
            candidates.append(post)
        if not candidates:
            return None
        # Prefer a post whose slug/title most closely matches the category.
        cat_name = _norm(str(cat.get("name") or ""))

        def score(post: dict[str, Any]) -> tuple[int, int]:
            title = _norm(_title_of(post))
            slug = str(post.get("slug") or "").lower()
            s = 0
            if slug == cat_slug or slug.startswith(cat_slug):
                s += 4
            if cat_name and (title == cat_name or cat_name in title or title in cat_name):
                s += 3
            if re.search(r"\[(?:wn|ln)\]|\((?:wn|ln)\)", _title_of(post), re.IGNORECASE):
                s += 2
            # Prefer shorter titles (index post, not a random note).
            return (s, -len(title))

        candidates.sort(key=score, reverse=True)
        return candidates[0]

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        cats = self._fetch_categories()
        posts = self._fetch_all_posts()
        novels: list[dict[str, Any]] = []
        for cat in cats:
            if not self._is_novel_category(cat):
                continue
            cat_slug = str(cat.get("slug") or "").lower()
            chapters = self._chapter_posts_for_category(cat_slug, posts)
            if not chapters:
                continue
            title = self._novel_title_for_category(cat, posts)
            has_mtl = self._is_mtl_novel(chapters)
            novels.append(
                {
                    "title": title,
                    "slug": cat_slug,
                    "url": f"{self.scraper.origin}category/{cat_slug}/",
                    "chapters": len(chapters),
                    "has_mtl": has_mtl,
                }
            )
        novels.sort(key=lambda r: str(r["title"]).casefold())
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels on {self.scraper.origin}")
        return novels

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _catalog_results(self, *, include_mtl: bool = False) -> list[SearchResult]:
        out: list[SearchResult] = []
        for r in self._catalog():
            if not include_mtl and r.get("has_mtl"):
                continue
            out.append(
                SearchResult(
                    title=str(r["title"]),
                    url=str(r["url"]),
                    info=f"{r['chapters']} chapters",
                )
            )
        return out

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.casefold().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog_results() if all(t in r.title.casefold() for t in terms)][
            :50
        ]

    # -- novel ----------------------------------------------------------- #

    def _resolve_category_slug(self, url: str) -> str:
        path = unquote(urlparse(url or "").path).strip("/")
        # /category/<slug>/...
        m = re.match(r"^category/([^/]+)", path, re.IGNORECASE)
        if m:
            return m.group(1).lower()

        # /YYYY/MM/DD/<post-slug>/ -> find which novel category it belongs to.
        m = re.match(r"^\d{4}/\d{2}/\d{2}/([^/]+)", path)
        if m:
            post_slug = m.group(1).lower()
            return self._category_slug_for_post_slug(post_slug)

        # Fallback: last path segment might be a category slug.
        slug = path.rsplit("/", 1)[-1].lower() if path else ""
        if slug:
            cat = self._category_by_slug(slug)
            if cat and self._is_novel_category(cat):
                return slug
        raise LNException(f"No novel category in URL: {url}")

    def _category_slug_for_post_slug(self, post_slug: str) -> str:
        posts = self._fetch_all_posts()
        novel_cats = self._novel_category_slugs()
        for post in posts:
            if str(post.get("slug") or "").lower() != post_slug.lower():
                continue
            slugs = _cat_slugs(post)
            # Direct novel category.
            for s in slugs:
                if s in novel_cats:
                    return s
            # Orphan teaser/uncategorized: match by prefix.
            if not (set(slugs) & novel_cats):
                prefix = _title_prefix(_title_of(post))
                if prefix:
                    for cat in self._fetch_categories():
                        if not self._is_novel_category(cat):
                            continue
                        cat_slug = str(cat.get("slug") or "").lower()
                        for other in posts:
                            if cat_slug not in _cat_slugs(other):
                                continue
                            if not _has_chapter_marker(_title_of(other)):
                                continue
                            other_pfx = _title_prefix(_title_of(other))
                            if other_pfx and (
                                other_pfx == prefix
                                or other_pfx.startswith(prefix)
                                or prefix.startswith(other_pfx)
                            ):
                                return cat_slug
            break
        raise LNException(f"No novel category for post: {post_slug}")

    def _extract_synopsis(self, content: str) -> str:
        if not content:
            return ""
        lines = html_to_lines(content)
        if not lines:
            return ""
        # Find synopsis start.
        start = 0
        found = False
        for i, line in enumerate(lines):
            m = _SYN_START_RE.match(line)
            if m:
                found = True
                rest = (m.group(1) or "").strip()
                # Skip bare parenthetical notes like "(Rough)" / "(From ...)".
                if rest and not re.fullmatch(r"\([^)]{0,80}\)", rest):
                    lines[i] = rest
                    start = i
                else:
                    start = i + 1
                break
        if not found:
            # No explicit "Synopsis:" label; skip metadata lines and take the
            # first paragraph block.
            start = 0

        out: list[str] = []
        for line in lines[start:]:
            if _TOC_STOP_LINE_RE.match(line):
                break
            # A chapter-like line after synopsis text has started is a TOC entry.
            if out and _CHAPTER_MARK_RE.search(line) and len(line) < 160:
                break
            if _SYN_STOP_RE.match(line) and out:
                break
            if _META_LINE_RE.match(line):
                # Skip metadata; don't stop (metadata often precedes synopsis).
                if not out:
                    continue
                # If we already have synopsis text, a metadata line means we
                # wandered into another section.
                break
            # Skip bare link-label lines.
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
            # Skip standalone short parenthetical notes.
            if re.fullmatch(r"\([^)]{0,120}\)", line.strip()):
                continue
            out.append(line)
            if sum(len(x) for x in out) > 4000:
                break
        # Trim leading empties/meta remnants.
        while out and (
            not out[0]
            or _META_LINE_RE.match(out[0])
            or re.fullmatch(r"\([^)]{0,120}\)", out[0].strip())
        ):
            out.pop(0)
        return "\n\n".join(out).strip()[:4000]

    def _extract_cover(self, content: str) -> str | None:
        if not content:
            return None
        soup = self.scraper.make_soup(content)
        for img in soup.find_all("img"):
            src = str(img.get("data-src") or img.get("data-orig-file") or img.get("src") or "")
            url = _img_url(src)
            if url:
                return url
        return None

    def _extract_author(self, content: str) -> str | None:
        if not content:
            return None
        for line in html_to_lines(content):
            m = re.match(r"^Author\s*[:：]\s*(.+)$", line, re.IGNORECASE)
            if m:
                author = squash_html_text(m.group(1))
                # Skip placeholder values.
                if author and author.casefold() not in {"n/a", "unknown", "-", "?"}:
                    return author
        return None

    def _extract_alternative_titles(self, content: str, *, novel_title: str = "") -> list[str]:
        if not content:
            return []
        novel_norm = _norm(novel_title) if novel_title else ""
        out: list[str] = []
        seen: set[str] = set()
        for line in html_to_lines(content):
            m = _ALT_TITLE_RE.match(line)
            if not m:
                continue
            raw = squash_html_text(m.group(1))
            if not raw or raw.casefold() in {
                "n/a",
                "unknown",
                "-",
                "?",
                "none",
                "null",
            }:
                continue
            # Split on common multi-value separators (keep plain commas inside a title).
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

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        cat_slug = self._resolve_category_slug(novel.url)
        cat = self._category_by_slug(cat_slug)
        if not cat or not self._is_novel_category(cat):
            raise LNException(f"No novel category for {self.novel_url}")

        posts = self._fetch_all_posts()
        cat_posts = self._posts_for_category(cat_slug, posts)
        chapters = [p for p in cat_posts if self._is_real_chapter(p)]
        chapters.sort(key=lambda p: (str(p.get("date") or ""), int(p.get("ID") or 0)))

        if not chapters:
            raise LNException(f"No readable chapter posts for {self.novel_url}")

        index_post = self._index_post_for_category(cat, posts)
        novel_title = self._novel_title_for_category(cat, posts)
        novel.title = novel_title

        index_content = str((index_post or {}).get("content") or "")
        synopsis = self._extract_synopsis(index_content)
        if synopsis:
            novel.synopsis = synopsis

        cover = self._extract_cover(index_content)
        if cover:
            novel.cover_url = cover

        author = self._extract_author(index_content)
        if author:
            novel.author = author

        alternative_titles = self._extract_alternative_titles(
            index_content, novel_title=novel_title
        )
        if alternative_titles:
            novel.alternative_titles = alternative_titles

        novel.is_mtl = self._is_mtl_novel(chapters)

        # Stabilize URL to the category URL.
        self.novel_url = f"{self.scraper.origin}category/{cat_slug}/"

        self._bodies = {}
        seen: set[str] = set()
        locked = 0
        for post in chapters:
            url = str(post.get("URL") or "").strip()
            if not url or url in seen:
                continue
            seen.add(url)
            if _is_password(post):
                locked += 1
                logger.info("Skipped locked chapter: %s", url)
                continue
            title = _strip_prefix(_title_of(post), novel_title)
            content = str(post.get("content") or "").strip()
            self._bodies[url] = content
            novel.chapters.append(
                Chapter(id=len(novel.chapters) + 1, url=url, title=title, volume=1)
            )

        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
        if not novel.chapters:
            raise LNException(f"No readable chapter posts for {self.novel_url}")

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

        soup = self.scraper.make_soup(html)
        chapter.body = self.cleaner.extract_contents(soup.body or soup)
