"""foolishtranslationss.wordpress.com — Foolish Translations, English fan translations of
Korean BL novels (WordPress.com).

Route: WordPress.com public API (``/posts/?type=page``). Each novel is a top-level
WordPress page and its chapters are child pages of that novel page. The novel page body
is the table of contents (TOC) and carries the synopsis/metadata. Chapter text is the
page body (no per-chapter request). Some chapters are missing from the TOC but exist as
child pages, and a chapter may be an orphan page (no parent) that is linked from the
TOC; both are resolved from the pages index, never by hardcoded list.

Novels with 0-1 on-site chapters (teasers/fragments, including dropped/licensed stubs
whose remaining content is off-site) are excluded from the catalog. Password-protected
chapters are skipped and logged (and raise ``LNException`` on direct download). Off-
site links (other translators, stores, manhwa hosts) are never followed. No MTL markers
were found on this site's own content (a "MTL" mention on the site's external-links
page refers to another site, not this one).
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/foolishtranslationss.wordpress.com"
_FIELDS = "ID,title,URL,slug,content,date,type,status,parent,featured_image"
_MAX_PAGES = 20

# A chapter-like title: numbered, or a known story-part label. Used only to recognise an
# orphan TOC link as a chapter (not to name/number chapters).
_CHAPTERISH_RE = re.compile(
    r"^\s*(?:\d+|chapter\b|part\b|prologue\b|epilogue\b|prelude\b|side\s*story\b"
    r"|extra\b|interlude\b|afterword\b|finale\b|volume\b)",
    re.IGNORECASE,
)
_DATE_PATH_RE = re.compile(r"/\d{4}/\d{2}/\d{2}/")
_AUTHOR_RE = re.compile(
    r"^(?:written\s+by|author(?:\s*/\s*illustrator)?)\s*[:/]?\s+(.+)$",
    re.IGNORECASE,
)
_BY_AUTHOR_RE = re.compile(r"^by\s+([A-Z].{1,80})$")
# Non-person publishing/format suffixes sometimes appended to author credits.
_AUTHOR_FORMAT_SUFFIX_RE = re.compile(
    r"(?:\s+)?(?:장편\s*소설|단편\s*소설|웹\s*소설|연재\s*소설|외전\s*소설|완결\s*소설)\s*$"
)
_ILLUSTRATOR_RE = re.compile(r"^(?:illustrator|illustrated\s+by)\s*[:/]\s*(.+)$", re.IGNORECASE)
_STATUS_LINE_RE = re.compile(r"^(?:status|tl\s*status)\s*[:/]\s*(.+)$", re.IGNORECASE)
_STATUS_TOKEN_RE = re.compile(
    r"^(?:completed?|ongoing|hiatus|dropped|cancelled|canceled|on\s*hold)$",
    re.IGNORECASE,
)
_DISCONTINUED_RE = re.compile(
    r"\b(?:discontinued|will\s+not\s+be\s+continued|won'?t\s+be\s+continued|dropped)\b",
    re.IGNORECASE,
)
_TOC_HEAD_RE = re.compile(
    r"^(?:table\s+of\s+contents|toc|chapters?|contents?|index|vol(?:ume)?\.?\s*\d*)\b",
    re.IGNORECASE,
)
_LABEL_RE = re.compile(
    r"^(?:synopsis|summary|description|about(?:\s+this\s+(?:novel|title|story))?|"
    r"chapters?|table\s+of\s+contents|toc|contents?|index|glossary|characters?|"
    r"titles?|organizations?|palaces?|other\b|notes?\b|news\b|vol(?:ume)?\.?\s*\d*|"
    r"side\s*story\b|extra\b)\s*[:\-]?\s*$",
    re.IGNORECASE,
)
_FIELD_LABEL_RE = re.compile(
    r"^(?:author|written\s+by|illustrator|illustrated\s+by|original\s+title|"
    r"alternative\s+names?|alt(?:ernative)?\s+titles?|status|tl\s*status|translator|"
    r"translation|genre|tags?|rating|r-?\d+|chapters?|volumes?|pages?)\s*[:/]",
    re.IGNORECASE,
)
# Decorative/placeholder cover markers (not a book cover).
_BAD_COVER_RE = re.compile(
    r"(?:gravatar|wp-block-cover__image-background|/pixel\.|"
    r"(?:^|[/?&])(placeholder|default|no[-_]?image|blank)(?:[.\-_?&]|$)|"
    r"data:image/)",
    re.IGNORECASE,
)
_DONATION_HOST_RE = re.compile(
    r"(^|\.)(ko-fi\.com|buymeacoffee\.com|paypal\.(?:com|me)|patreon\.com)$",
    re.IGNORECASE,
)
_SUPPORT_HOST_RE = _DONATION_HOST_RE
# Nav/support link labels inside chapter bodies.
_NAV_LINK_RE = re.compile(
    r"^\W*(?:(?:previous|next|prev)\s+(?:chapter|part)|home|menu|site\s+menu|"
    r"table\s+of\s+contents|toc|index|back|click\s+here)\b",
    re.IGNORECASE,
)
_NAV_PHRASE_RE = re.compile(
    r"(?:previous|next|prev)\s+(?:chapter|part)|\bhome\b|\bmenu\b|site\s+menu|"
    r"table\s+of\s+contents|\btoc\b|\bindex\b|\bback\b",
    re.IGNORECASE,
)
_PROMO_RE = re.compile(
    r"\b(?:buy\s+me\s+a\s+coffee|ko-?fi|patreon|discord|support\s+me\s+on|"
    r"donate|leave\s+a\s+tip|join\s+(?:my|our)\s+discord)\b",
    re.IGNORECASE,
)
_STOP_BLOCK_RE = re.compile(r"^\s*(?:stop\s+\d+|end\s+of\s+chapter)\b", re.IGNORECASE)
_RATING_TAG_RE = re.compile(r"^(?:r-?\d+|\d+\+|mature|nsfw|18\+)$", re.IGNORECASE)


def _text_of(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html or "")).split())


def _lines_of(html: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|tr|blockquote)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    return [line for raw in unescape(text).split("\n") if (line := " ".join(raw.split()))]


def _path_of(url: str) -> str:
    return urlparse(url).path.rstrip("/")


def _slug_of(url: str) -> str:
    segs = [s for s in unquote(urlparse(url).path).split("/") if s]
    return segs[-1].lower() if segs else ""


def _page_id_from_url(url: str) -> int | None:
    m = re.search(r"[?&]page_id=(\d+)", url or "")
    return int(m.group(1)) if m else None


def _is_chapterish_title(title: str) -> bool:
    t = " ".join(unescape(title or "").split())
    if not t:
        return False
    return bool(_CHAPTERISH_RE.match(t)) or bool(re.search(r"\d", t))


def _looks_like_chapter_link(href: str) -> bool:
    slug = _slug_of(href)
    if not slug:
        return False
    if re.search(r"\d", slug):
        return True
    return bool(_CHAPTERISH_RE.match(slug.replace("-", " ")))


def _leading_number(title: str) -> int | None:
    m = re.match(r"^\s*(?:chapter\s+|part\s+)?(\d+)\b", (title or "").strip(), re.IGNORECASE)
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def _orphan_belongs_to_novel(
    page: dict[str, Any], landing: dict[str, Any], children: list[dict[str, Any]]
) -> bool:
    # URL is under the novel's own slug path.
    novel_slug = (landing.get("slug") or "").lower()
    path = _path_of(page.get("URL") or "").lower()
    if novel_slug and path.startswith(f"/{novel_slug}/"):
        return True
    # Leading chapter number fills a gap / sits adjacent to this novel's children.
    num = _leading_number(unescape(page.get("title") or ""))
    if num is None:
        return False
    child_nums = {
        n for c in children if (n := _leading_number(unescape(c.get("title") or ""))) is not None
    }
    if not child_nums or num in child_nums:
        return False
    return num - 1 in child_nums or num + 1 in child_nums


_NAV_SLUGS = {
    "faq",
    "home",
    "news-and-updates",
    "links-to-translations-i-enjoy",
    "tower-of-bl",
    "other-info",
    "wp-login.php",
    "feed",
    "comments",
}


def _is_nav_slug(slug: str) -> bool:
    return (slug or "").lower() in _NAV_SLUGS


def _clean_title(title: str) -> str:
    t = unescape(title or "").replace("\xa0", " ")
    t = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", t)
    return " ".join(t.split())


def _status_from_value(value: str) -> NovelStatus | None:
    v = (value or "").strip().lower()
    if not v:
        return None
    if re.search(r"\b(?:complete|completed|finished|ended)\b", v):
        return NovelStatus.completed
    if re.search(r"\b(?:ongoing|in\s*progress|updating)\b", v):
        return NovelStatus.ongoing
    if re.search(r"\b(?:hiatus|on\s*hold|paused)\b", v):
        return NovelStatus.hiatus
    if re.search(r"\b(?:dropped|cancelled|canceled|discontinued)\b", v):
        return NovelStatus.cancelled
    return None


def _status_from_text(text: str) -> NovelStatus | None:
    t = (text or "").strip()
    if not t:
        return None
    # Explicit "Status: ..." / "TL Status: ..." label.
    for line in _lines_of(f"<p>{t}</p>") if "<" in t else [t]:
        m = _STATUS_LINE_RE.match(line)
        if m:
            st = _status_from_value(m.group(1))
            if st is not None:
                return st
    # Short standalone token / title marker like "(Completed)".
    m2 = re.search(r"\((completed|ongoing|hiatus|dropped|cancelled|canceled)\)", t, re.IGNORECASE)
    if m2:
        return _status_from_value(m2.group(1))
    if _STATUS_TOKEN_RE.match(t):
        return _status_from_value(t)
    if _DISCONTINUED_RE.search(t):
        return NovelStatus.cancelled
    return None


def _clean_author_name(value: str) -> str:
    name = (value or "").strip()
    if not name:
        return ""
    # Strip non-person format suffixes/markers (publishing labels).
    prev = None
    while prev != name:
        prev = name
        name = _AUTHOR_FORMAT_SUFFIX_RE.sub("", name).strip()
    # Drop redundant CJK alternates when a primary Latin name is present.
    if re.search(r"[A-Za-z]", name):
        # Trailing parenthesized CJK alternate: "Name (한글)" / "Name ( 한글 )".
        name = re.sub(
            r"\s*[\(（]\s*[\u3400-\u9fff\uac00-\ud7af\u3130-\u318f\uf900-\ufaff"
            r"\s·・•]+\s*[\)）]\s*$",
            "",
            name,
        ).strip()
        # Trailing slash CJK alternate: "Name /한글".
        name = re.sub(
            r"\s*/\s*[\u3400-\u9fff\uac00-\ud7af\u3130-\u318f\uf900-\ufaff"
            r"\s·・•]+\s*$",
            "",
            name,
        ).strip()
        # Trailing bare CJK alternate transliteration: "Name 한글이름".
        name = re.sub(
            r"\s+[\u3400-\u9fff\uac00-\ud7af\u3130-\u318f\uf900-\ufaff]"
            r"[\u3400-\u9fff\uac00-\ud7af\u3130-\u318f\uf900-\ufaff\s·・•]*\s*$",
            "",
            name,
        ).strip()
    return name


class FoolishTranslationsCrawler(CrawlerTemplate):
    base_url = ["https://foolishtranslationss.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._pages_cache: list[dict[str, Any]] | None = None
        self._rows_cache: list[dict[str, Any]] | None = None
        self._bodies: dict[str, str] = {}
        self._page_by_id: dict[int, dict[str, Any]] | None = None
        self._page_by_slug: dict[str, dict[str, Any]] | None = None

    # ------------------------------------------------------------------
    # WP.com pages API
    # ------------------------------------------------------------------

    def _fetch_pages(self) -> list[dict[str, Any]]:
        """Every WordPress page on the site, oldest first. Raises on partial/empty reads."""
        pages: list[dict[str, Any]] = []
        for page_num in range(1, _MAX_PAGES + 1):
            url = f"{_API}/posts/?type=page&number=100&page={page_num}&fields={_FIELDS}"
            data = self.scraper.get_json(url)
            batch = data.get("posts") or []
            if not batch:
                if page_num == 1:
                    raise LNException(f"No pages returned by {url}")
                break
            pages.extend(batch)
            # When fewer than requested were returned, this is the last page.
            if len(batch) < 100:
                break
        else:
            raise LNException(f"More than {_MAX_PAGES} page batches on {self.scraper.origin}")
        if len(pages) < 5:
            raise LNException(f"Too few pages on {self.scraper.origin} ({len(pages)})")
        return pages

    def _all_pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is None:
            self._pages_cache = self._fetch_pages()
        return self._pages_cache

    def _page_index(self) -> dict[int, dict[str, Any]]:
        cached = getattr(self, "_page_by_id", None)
        if cached is None:
            cached = {p["ID"]: p for p in self._all_pages() if p.get("ID")}
            self._page_by_id = cached
        return cached

    def _slug_index(self) -> dict[str, dict[str, Any]]:
        cached = getattr(self, "_page_by_slug", None)
        if cached is None:
            idx: dict[str, dict[str, Any]] = {}
            for p in self._all_pages():
                slug = (p.get("slug") or "").lower()
                if slug:
                    idx.setdefault(slug, p)
                # Also index by the last URL segment (may differ from slug for encoded forms).
                last = _slug_of(p.get("URL") or "")
                if last:
                    idx.setdefault(last, p)
                    idx.setdefault(unquote(last).lower(), p)
            cached = idx
            self._page_by_slug = cached
        return cached

    # ------------------------------------------------------------------
    # Novel / chapter discovery
    # ------------------------------------------------------------------

    def _children_of(self, parent_id: int) -> list[dict[str, Any]]:
        kids = [p for p in self._all_pages() if (p.get("parent") or {}).get("ID") == parent_id]
        # Stable base order: date then id (TOC reorders later).
        kids.sort(key=lambda p: (p.get("date") or "", p.get("ID") or 0))
        return kids

    def _is_novel_landing(
        self, page: dict[str, Any], children_by_parent: dict[int, list[dict[str, Any]]]
    ) -> bool:
        # Top-level page only.
        if (page.get("parent") or {}).get("ID"):
            return False
        kids = children_by_parent.get(page["ID"], [])
        # Exclude teasers/fragments: 0-1 on-site chapter means not a real novel entry.
        return len(kids) >= 2

    def _novel_landing_pages(self) -> list[dict[str, Any]]:
        children_by_parent: dict[int, list[dict[str, Any]]] = {}
        for p in self._all_pages():
            pid = (p.get("parent") or {}).get("ID")
            if pid:
                children_by_parent.setdefault(pid, []).append(p)
        return [p for p in self._all_pages() if self._is_novel_landing(p, children_by_parent)]

    def _toc_links(self, page: dict[str, Any]) -> list[str]:
        """URLs linked from a landing page, in document order."""
        return re.findall(r'href="([^"]+)"', page.get("content") or "")

    def _resolve_page_ref(self, href: str) -> dict[str, Any] | None:
        href_s = (href or "").strip()
        if not href_s or href_s.startswith("#"):
            return None
        # Resolve relative links against home.
        abs_url = urljoin(self.scraper.origin, href_s)
        host = urlparse(abs_url).netloc
        home_host = urlparse(self.scraper.origin).netloc
        if host and host != home_host:
            return None
        # page_id form
        pid = _page_id_from_url(abs_url)
        if pid is not None:
            return self._page_index().get(pid)
        slug = _slug_of(abs_url)
        if not slug:
            return None
        idx = self._slug_index()
        return idx.get(slug) or idx.get(unquote(slug).lower())

    def _chapter_pages_for(self, landing: dict[str, Any]) -> list[dict[str, Any]]:
        """Chapter pages for a novel: children + orphan TOC links, in TOC order then date."""
        landing_id = landing["ID"]
        children = self._children_of(landing_id)
        landing_ids = {p["ID"] for p in self._novel_landing_pages()}

        ordered: list[dict[str, Any]] = []
        seen: set[int] = set()

        def add_page(page: dict[str, Any] | None) -> None:
            if not page:
                return
            pid = page.get("ID")
            if not pid or pid in seen:
                return
            # Must be this novel's child, or an orphan chapter linked from this TOC.
            parent_id = (page.get("parent") or {}).get("ID")
            if parent_id == landing_id:
                pass
            elif parent_id is None and pid not in landing_ids:
                # Orphan page: only accept if it looks like a chapter (number/part label)
                # and plausibly belongs to this novel (not a stray link from widgets).
                title = unescape(page.get("title") or "")
                if not _is_chapterish_title(title):
                    logger.debug(
                        "Skip non-chapter orphan TOC link on %s: %s",
                        landing.get("slug"),
                        page.get("slug"),
                    )
                    return
                if not _orphan_belongs_to_novel(page, landing, children):
                    logger.debug(
                        "Skip orphan chapter not belonging to %s: %s",
                        landing.get("slug"),
                        page.get("slug"),
                    )
                    return
                logger.info(
                    "Including orphan chapter page linked from %s TOC: %s",
                    landing.get("slug"),
                    page.get("slug"),
                )
            else:
                # Child of another novel or a novel landing page.
                return
            seen.add(pid)
            ordered.append(page)

        # 1) TOC order first.
        home_host = urlparse(self.scraper.origin).netloc
        for href in self._toc_links(landing):
            href_s = (href or "").strip()
            if not href_s or href_s.startswith("#"):
                continue
            abs_url = urljoin(self.scraper.origin, href_s)
            host = urlparse(abs_url).netloc
            if host and host != home_host:
                if _looks_like_chapter_link(href_s):
                    logger.info(
                        "Skipped off-site TOC link on %s: %s",
                        landing.get("slug"),
                        href_s,
                    )
                else:
                    logger.debug(
                        "Skipped off-site link on %s: %s",
                        landing.get("slug"),
                        href_s,
                    )
                continue
            page = self._resolve_page_ref(abs_url)
            if page is None:
                slug = _slug_of(abs_url)
                if slug and not _is_nav_slug(slug):
                    if _looks_like_chapter_link(href_s):
                        logger.info(
                            "Skipped unresolved TOC link on %s: %s",
                            landing.get("slug"),
                            href_s,
                        )
                    else:
                        logger.debug(
                            "Skipped unresolved link on %s: %s",
                            landing.get("slug"),
                            href_s,
                        )
                continue
            add_page(page)

        # 2) Missing children (exist as child pages but absent from TOC) inserted by date.
        missing = [p for p in children if p["ID"] not in seen]
        for m in sorted(missing, key=lambda x: (x.get("date") or "", x.get("ID") or 0)):
            inserted = False
            for i, o in enumerate(ordered):
                if (o.get("date") or "", o.get("ID") or 0) > (
                    m.get("date") or "",
                    m.get("ID") or 0,
                ):
                    ordered.insert(i, m)
                    seen.add(m["ID"])
                    inserted = True
                    break
            if not inserted:
                ordered.append(m)
                seen.add(m["ID"])

        return ordered

    # ------------------------------------------------------------------
    # Catalog
    # ------------------------------------------------------------------

    def _build_rows(self) -> list[dict[str, Any]]:
        landings = self._novel_landing_pages()
        rows: list[dict[str, Any]] = []
        for page in landings:
            chapters = self._chapter_pages_for(page)
            if len(chapters) < 2:
                logger.info(
                    "Skip teaser/fragment novel %s (%d chapter page(s))",
                    page.get("slug"),
                    len(chapters),
                )
                continue
            rows.append(
                {
                    "id": page["ID"],
                    "slug": page.get("slug") or "",
                    "title": _clean_title(unescape(page.get("title") or "")),
                    "url": page.get("URL") or f"{self.scraper.origin}{page.get('slug', '')}/",
                    "count": len(chapters),
                }
            )
        if len(rows) < 5:
            raise LNException(
                f"Only {len(rows)} novels found on {self.scraper.origin}; refusing partial catalog"
            )
        rows.sort(key=lambda r: r["title"].lower())
        return rows

    def _rows(self) -> list[dict[str, Any]]:
        if self._rows_cache is None:
            self._rows_cache = self._build_rows()
        return self._rows_cache

    def _catalog(self) -> list[SearchResult]:
        return [
            SearchResult(title=r["title"], url=r["url"], info=f"{r['count']} chapters")
            for r in self._rows()
        ]

    def search(self, query: str = "") -> list[SearchResult]:
        """Search the locally cached catalog (there is no live site search)."""
        q = (query or "").strip().lower()
        if not q:
            return self._catalog()
        terms = [t for t in re.split(r"\s+", q) if t]
        out = []
        for row in self._rows():
            hay = row["title"].lower()
            if all(t in hay for t in terms):
                out.append(
                    SearchResult(
                        title=row["title"],
                        url=row["url"],
                        info=f"{row['count']} chapters",
                    )
                )
        return out

    # ------------------------------------------------------------------
    # Novel info
    # ------------------------------------------------------------------

    def _resolve_landing(self) -> dict[str, Any]:
        want_slug = _slug_of(self.novel_url)
        want_path = _path_of(self.novel_url)
        # Prefer a known novel landing page.
        for page in self._novel_landing_pages():
            if (page.get("slug") or "").lower() == want_slug:
                return page
            if _path_of(page.get("URL") or "") == want_path:
                return page
        # Fallback: any top-level page matching the slug.
        for page in self._all_pages():
            if (page.get("parent") or {}).get("ID"):
                continue
            if (page.get("slug") or "").lower() == want_slug:
                # Only accept it if it has chapters; otherwise it's not a novel entry.
                kids = self._chapter_pages_for(page)
                if len(kids) >= 2:
                    return page
        raise LNException(f"No novel page for {self.novel_url}")

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        landing = self._resolve_landing()
        novel.title = _clean_title(unescape(landing.get("title") or ""))
        novel.author = self._extract_author(landing)
        novel.synopsis = self._extract_synopsis(landing)
        novel.cover_url = self._extract_cover(landing) or ""
        status = self._extract_status(landing)
        novel.status = status.value
        alt_titles = self._extract_alt_titles(landing, novel.title)
        if alt_titles:
            novel.alternative_titles = alt_titles
        tags, genres = self._extract_tags(landing)
        if tags:
            novel.tags = tags
        if genres:
            novel.genres = genres

        chapters = self._chapter_pages_for(landing)
        if len(chapters) < 2:
            raise LNException(
                f"Novel has too few on-site chapter pages ({len(chapters)}): {self.novel_url}"
            )

        self._bodies = {}
        seen: set[str] = set()
        locked = 0
        for page in chapters:
            url = page.get("URL") or ""
            if not url or url in seen:
                continue
            seen.add(url)
            content = page.get("content") or ""
            if self._is_locked(content):
                locked += 1
                logger.info("Skipped locked chapter: %s", url)
                continue
            body = content.strip()
            if not body:
                logger.warning("Skipped empty chapter page: %s", url)
                continue
            self._bodies[url] = body
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=url,
                    title=_clean_title(unescape(page.get("title") or "")),
                    volume=1,
                )
            )

        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
        if not novel.chapters:
            raise LNException(f"No unlocked chapters for {self.novel_url}")

        novel.volumes = [Volume(id=1)]

    @staticmethod
    def _is_locked(content: str) -> bool:
        return "post-password-form" in (content or "")

    def _extract_author(self, landing: dict[str, Any]) -> str:
        for line in _lines_of(landing.get("content") or "")[:40]:
            m = _AUTHOR_RE.match(line) or _BY_AUTHOR_RE.match(line)
            if not m:
                continue
            value = m.group(1).strip()
            if value:
                # If it contains "Illustrated by" mashed in, cut there.
                value = re.split(
                    r"\s+illustrat(?:ed|or)\b", value, maxsplit=1, flags=re.IGNORECASE
                )[0].strip()
                value = _clean_author_name(value)
                if value:
                    return value
        return ""

    def _extract_status(self, landing: dict[str, Any]) -> NovelStatus:
        # Check title first (explicit marker like "(Completed)").
        title = unescape(landing.get("title") or "")
        st = _status_from_text(title)
        if st is not None:
            return st
        # Check early lines for explicit "Status:" / "TL Status:" labels.
        for line in _lines_of(landing.get("content") or "")[:120]:
            m = _STATUS_LINE_RE.match(line)
            if m:
                st = _status_from_value(m.group(1))
                if st is not None:
                    return st
            # A standalone status token line (rare but explicit).
            if _STATUS_TOKEN_RE.match(line):
                st = _status_from_value(line)
                if st is not None:
                    return st
        # Explicit discontinuation notice on landing page.
        text = _text_of(landing.get("content") or "")
        if _DISCONTINUED_RE.search(text):
            return NovelStatus.completed
        return NovelStatus.unknown

    def _extract_synopsis(self, landing: dict[str, Any]) -> str:
        html = landing.get("content") or ""
        lines = _lines_of(html)
        if not lines:
            return ""

        title_norm = _clean_title(unescape(landing.get("title") or "")).lower()

        def _is_noise(line: str) -> bool:
            return bool(
                _AUTHOR_RE.match(line)
                or _BY_AUTHOR_RE.match(line)
                or _ILLUSTRATOR_RE.match(line)
                or _FIELD_LABEL_RE.match(line)
                or _LABEL_RE.match(line)
                or _TOC_HEAD_RE.match(line)
                or re.match(
                    r"^(?:home|menu|site\s+menu|back|next|alternate\s+cover|cover\b)\b",
                    line,
                    re.IGNORECASE,
                )
            )

        # Find an explicit "About/Synopsis/Summary/Description" heading.
        start = None
        for i, line in enumerate(lines):
            if not re.match(
                r"^(?:about\b|synopsis\b|summary\b|description\b)", line, re.IGNORECASE
            ):
                continue
            # Skip nav-TOC false positives: a real synopsis heading is followed by
            # content, not by another label/TOC marker.
            if len(line) <= 80:
                ahead = [x for x in lines[i + 1 : i + 5] if x]
                if ahead and all(_is_noise(x) or _TOC_HEAD_RE.match(x) for x in ahead[:3]):
                    continue
                start = i + 1
                break
            # "About this title: ..." same line (rare) - keep rest.
            start = i
            break

        # Fallback: take text before the TOC starts.
        if start is None:
            start = 0

        stop_re = re.compile(
            r"^(?:genre|tags?|trigger\s*warnings?|translation\s+notes?|translator'?s?\s+notes?|"
            r"translator'?s?\s+synopsis|glossary|characters?|titles?|organizations?|palaces?|"
            r"kingdoms?\b|other\s+books?\b|news\s+and\s+updates\b|table\s+of\s+contents|toc\b|"
            r"chapters?\b|chapter\s+list\b|contents\b|index\b|message\s+from\s+the\s+translator|"
            r"please\s+report\s+errors|contact\s*:?)\b",
            re.IGNORECASE,
        )
        # Also stop at a "Volume N" / "V N" heading when we are in TOC territory.
        volume_head_re = re.compile(r"^(?:volume|vol\.?|v)\s*\d+\b", re.IGNORECASE)

        out: list[str] = []
        for line in lines[start:]:
            # Stop at explicit section labels.
            if stop_re.match(line):
                break
            # Stop at volume heading.
            if volume_head_re.match(line):
                break
            # Skip author/illustrator/field labels.
            if (
                _AUTHOR_RE.match(line)
                or _BY_AUTHOR_RE.match(line)
                or _ILLUSTRATOR_RE.match(line)
                or _FIELD_LABEL_RE.match(line)
            ):
                continue
            # Skip the page title echo / emoji-only noise.
            if len(line) <= 2:
                continue
            if title_norm:
                normed_title = re.sub(r"[^\w\s]", "", title_norm).strip().lower()
                normed_line = re.sub(r"[^\w\s]", "", line).strip().lower()
                if normed_line == normed_title:
                    continue
                # Short title echo that may include an alt title suffix.
                if (
                    not out
                    and normed_title
                    and normed_line.startswith(normed_title)
                    and len(line) < 80
                ):
                    continue
            # Skip bare year / short numeric-only metadata before synopsis starts.
            if not out and re.match(r"^\d{4}\s*$", line):
                continue
            # Skip a standalone CJK alt-title line (no Latin words) at start.
            if (
                not out
                and re.search(r"[\uac00-\ud7af\u3040-\u9fff]", line)
                and not re.search(r"[A-Za-z]{3,}", line)
            ):
                continue
            # Skip lines that are just a URL or "Home/Menu" crumbs.
            if re.match(r"^(?:home|menu|site\s+menu|back|next)\b", line, re.IGNORECASE):
                continue
            # Skip lines that look like chapter entries (number + title) when they appear in bulk.
            if re.match(r"^\d+\s+[\w(]", line) and len(line) < 120:
                # Could be TOC line; if we haven't collected any real synopsis, skip.
                if not out:
                    continue
                # If we already have synopsis text, a numbered line probably means TOC started.
                break
            # Skip obvious TOC heading lines.
            if _TOC_HEAD_RE.match(line) and not out:
                continue
            # Skip dictionary-definition style lines at start ("pal·ace/..." "bar·do/...").
            if not out and re.search(r"/[^/]{1,40}/", line) and "noun" in line.lower():
                continue
            # Skip very short label-like lines before synopsis starts.
            if not out and _LABEL_RE.match(line):
                continue
            # Skip image-alt-like or cover credit lines.
            if not out and re.match(r"^(?:alternate\s+cover|cover\b)", line, re.IGNORECASE):
                continue
            # A "Side Story N" / "Part N" line at start is TOC, not synopsis.
            if not out and re.match(
                r"^(?:side\s+story|volume|vol\.?|part\s+\d)\b", line, re.IGNORECASE
            ):
                continue
            # Skip lines that are just punctuation/noise.
            if not out and re.match(r"^[\W\d\s]*$", line):
                continue
            # Stop if we hit a line that is clearly a chapter link label after we have text.
            if (
                out
                and re.match(r"^(?:prologue|prelude|epilogue)\b", line, re.IGNORECASE)
                and len(line) < 80
            ):
                break
            out.append(line)
            # Don't return an absurdly long "synopsis" that swallowed the page.
            if len("\n".join(out)) > 2000:
                break

        # Trim trailing meta-like lines.
        while out and (
            _FIELD_LABEL_RE.match(out[-1])
            or stop_re.match(out[-1])
            or re.match(r"^(?:read\s+more|show\s+more)\b", out[-1], re.IGNORECASE)
        ):
            out.pop()

        synopsis = "\n".join(out).strip()
        # If we accidentally captured nothing useful or captured a giant TOC, discard.
        if len(synopsis) < 20:
            return ""
        # Guard: too many short numbered lines means we grabbed TOC.
        numbered = sum(1 for line in out if re.match(r"^\d+\b", line))
        if numbered >= 4 and numbered >= len(out) / 2:
            return ""
        return synopsis

    def _extract_alt_titles(self, landing: dict[str, Any], novel_title: str) -> list[str]:
        title = novel_title or ""
        norm_title = re.sub(r"[^\w\s]", "", title).strip().lower()
        alts: list[str] = []
        for line in _lines_of(landing.get("content") or "")[:8]:
            if _AUTHOR_RE.match(line) or _BY_AUTHOR_RE.match(line) or _ILLUSTRATOR_RE.match(line):
                continue
            if re.match(
                r"^(?:volume|vol\.?|chapter|part|prelude|prologue|side\s+story)\b",
                line,
                re.IGNORECASE,
            ):
                break
            parts = re.split(r"\s+[–—-]\s+", line, maxsplit=1)
            if len(parts) == 2:
                for candidate in (parts[0].strip(), parts[1].strip()):
                    norm_c = re.sub(r"[^\w\s]", "", candidate).strip().lower()
                    if not norm_c or norm_c == norm_title:
                        continue
                    if re.search(r"[\uac00-\ud7af\u3040-\u9fff]", candidate):
                        alts.append(candidate)
                continue
            if re.search(r"[\uac00-\ud7af\u3040-\u9fff]", line) and not re.search(
                r"[A-Za-z]{3,}", line
            ):
                candidate = line.strip()
                norm_c = re.sub(r"[^\w\s]", "", candidate).strip().lower()
                if candidate and norm_c != norm_title:
                    alts.append(candidate)
                continue
            if norm_title and re.search(r"[\uac00-\ud7af\u3040-\u9fff]", line):
                norm_line = re.sub(r"[^\w\s]", "", line).strip().lower()
                if norm_line.startswith(norm_title):
                    for i, ch in enumerate(line):
                        if "\uac00" <= ch <= "\ud7af" or "\u3000" <= ch <= "\u9fff":
                            candidate = line[i:].strip()
                            if candidate:
                                alts.append(candidate)
                            break
        seen: set[str] = set()
        out: list[str] = []
        for alt in alts:
            key = alt.lower()
            if key in seen or not alt:
                continue
            seen.add(key)
            out.append(alt)
        return out

    def _extract_cover(self, landing: dict[str, Any]) -> str | None:
        # Featured image first.
        cover = (landing.get("featured_image") or "").split("?")[0].strip()
        if cover and self._is_good_cover(cover):
            return self.absolute_url(cover)

        # First plausible image in page content.
        for m in re.finditer(
            r'<img\b[^>]*\bsrc="([^"]+)"[^>]*>',
            landing.get("content") or "",
            re.IGNORECASE,
        ):
            src = (m.group(1) or "").strip()
            if src and self._is_good_cover(src):
                return self.absolute_url(src)
        return None

    def _is_good_cover(self, url: str) -> bool:
        if not url:
            return False
        low = url.lower()
        if low.startswith("data:"):
            return False
        if _BAD_COVER_RE.search(low):
            return False
        host = urlparse(url).netloc.lower()
        if _DONATION_HOST_RE.search(host):
            return False
        # Obvious tracker/pixel dimensions in name.
        return not re.search(r"(?:^|[/_-])(?:pixel|spacer|blank|1x1)(?:[.\-_]|$)", low)

    def _extract_tags(self, landing: dict[str, Any]) -> tuple[list[str], list[str]]:
        html = landing.get("content") or ""
        lines = _lines_of(html)
        tags: list[str] = []
        genres: list[str] = []
        in_tags = False
        in_genre = False
        for line in lines:
            if re.match(r"^tags?\s*:?\s*$", line, re.IGNORECASE):
                in_tags = True
                in_genre = False
                continue
            if re.match(r"^genres?\s*:?\s*$", line, re.IGNORECASE):
                in_genre = True
                in_tags = False
                continue
            if in_tags or in_genre:
                # Stop at next section heading.
                if re.match(
                    r"^(?:trigger\s*warnings?|translation\s+notes?|glossary|characters?|"
                    r"news\b|other\b|chapters?\b|volume\b|about\b|synopsis\b|summary\b|"
                    r"please\s+report|tags?\b|genres?\b)\b",
                    line,
                    re.IGNORECASE,
                ):
                    # A new tags/genres heading is handled above on next iteration,
                    # but other headings end the section.
                    if re.match(r"^(?:tags?|genres?)\s*:?\s*$", line, re.IGNORECASE):
                        pass
                    else:
                        in_tags = False
                        in_genre = False
                        continue
                # Skip long prose lines.
                if len(line) > 60:
                    in_tags = False
                    in_genre = False
                    continue
                # Skip rating tokens.
                if _RATING_TAG_RE.match(line.strip()):
                    continue
                # Skip "Vol 1..." / page counts.
                if re.match(r"^(?:vol|volume|chapter|part)\b", line, re.IGNORECASE):
                    continue
                candidate = line.strip(" -•\t")
                if not candidate or len(candidate) > 40:
                    continue
                # Skip generic type label "Novel/Web Novel".
                if candidate.lower() in {"novel", "web novel", "light novel"}:
                    continue
                (tags if in_tags else genres).append(candidate)

        def _dedupe(items: list[str]) -> list[str]:
            seen: set[str] = set()
            out: list[str] = []
            for t in items:
                k = t.lower()
                if k in seen:
                    continue
                seen.add(k)
                out.append(t)
            return out

        return _dedupe(tags), _dedupe(genres)

    # ------------------------------------------------------------------
    # Chapter body
    # ------------------------------------------------------------------

    def download_chapter(self, chapter: Chapter) -> None:
        html = getattr(self, "_bodies", {}).pop(chapter.url, "")
        if html:
            chapter.body = self._clean_body_html(html)
            return

        # Fallback: fetch the page directly.
        soup = self.scraper.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        tag = soup.select_one("div.entry-content, div.wp-block-post-content, article")
        if tag is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if "post-password-form" in str(tag):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        chapter.body = self._clean_body_html(str(tag))

    def _clean_body_html(self, html: str) -> str:
        soup = self.scraper.make_soup(html)
        root = soup.body or soup

        # Remove obvious non-content elements.
        for bad in root.select(
            "script, style, noscript, iframe, form, nav, .sharedaddy, .wp-block-buttons, "
            ".jp-relatedposts, .wpcnt, #jp-post-flair"
        ):
            bad.decompose()

        # Remove nav/support links and unwrap empty containers left behind.
        for a in list(root.select("a[href]")):
            href = str(a.get("href") or "").strip()
            label = a.get_text(" ", strip=True)
            host = urlparse(href).netloc.lower()
            if (
                _NAV_LINK_RE.match(label)
                or _SUPPORT_HOST_RE.search(host)
                or label.strip() in {"Home", "Menu", "Next", "Back", "Title", "Site Menu"}
            ):
                parent = a.parent
                a.decompose()
                if (
                    parent is not None
                    and getattr(parent, "name", None) in {"p", "div", "span"}
                    and not parent.get_text(strip=True)
                    and not parent.find("img")
                ):
                    parent.decompose()

        # Remove blocks that are only nav residue (arrows/punctuation/whitespace) after link removal.
        for el in list(root.find_all(["p", "div", "span"])):
            if el.parent is None:
                continue
            text = el.get_text(" ", strip=True)
            if not text:
                continue
            if not el.find("img") and re.fullmatch(r"[\s|«»<>‹›\-/《》\[\]·•.=~*]+", text):
                el.decompose()

        # Drop pure-nav / promo / boilerplate blocks.
        for el in list(root.find_all(["p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6"])):
            if el.parent is None:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            # Reading time / stop markers like "55–82 minutes", "Stop 7–11 minutes".
            if re.match(r"^(?:stop\s+)?\d+\s*[–-]\s*\d+\s+minutes?\b", text, re.IGNORECASE):
                el.decompose()
                continue
            # Scroll-to-top markers.
            if text in {"Up ☝🏻", "Up ☝", "☝🏻", "☝", "Up"}:
                el.decompose()
                continue
            # Pure nav blocks (arrows / Home Menu / Previous Next).
            if (
                len(text) <= 160
                and not re.sub(r"[\s|«»<>‹›\-/]+", "", _NAV_PHRASE_RE.sub("", text))
                and (_NAV_PHRASE_RE.search(text) or re.match(r"^[\s|«»<>‹›\-/]+$", text))
            ):
                el.decompose()
                continue
            # Promo/support one-liners.
            if (
                len(text) <= 300
                and _PROMO_RE.search(text)
                and len(text) < 200
                and re.match(
                    r"^(?:support|donate|buy\s+me|join\s+my|join\s+our)\b",
                    text,
                    re.IGNORECASE,
                )
            ):
                el.decompose()
                continue
            # Anti-piracy watermarks / stolen-copy notices.
            if len(text) <= 500 and re.search(
                r"reading\s+this\s+anywhere\s+other\s+than|stolen\s+from\s+the\s+translator"
                r"|if\s+you.{0,40}reading\s+this\s+(?:anywhere|on\s+another\s+site)"
                r"|read\s+(?:this\s+)?(?:at|on)\s+(?:the\s+)?(?:original|translator.?s?\s+(?:site|website))",
                text,
                re.IGNORECASE,
            ):
                el.decompose()
                continue
            # Repeated footer note about translator notes / parentheses (site boilerplate).
            if len(text) <= 400 and re.search(
                r"all\s+(?:parentheses|translator\s+notes)\b.*\b(?:translator\s+notes|placed\s+by\s+the\s+author)\b",
                text,
                re.IGNORECASE,
            ):
                el.decompose()
                continue
            # "This is a completely unedited..." disclaimer line (meta).
            if len(text) <= 300 and re.match(
                r"^this\s+is\s+a\s+completely\s+unedited\b", text, re.IGNORECASE
            ):
                el.decompose()
                continue

        # Remove empty containers left behind.
        for el in list(root.find_all(["p", "div", "span"])):
            if el.parent is None:
                continue
            if not el.get_text(strip=True) and not el.find(["img", "hr", "br"]):
                el.decompose()

        return self.cleaner.extract_contents(root)
