"""StarveCleric (starvecleric.wordpress.com) — English fan translations of
Chinese web/light novels, read through the public WordPress.com REST API
(``public-api.wordpress.com/rest/v1.1/sites/<host>/``).

Novels are top-level WordPress *pages* (index pages) whose table of contents
links to same-host chapter content: either child *pages* (under the novel's
path) or dated *posts*. Off-site chapter links (other hosts / external reading
platforms) are never read; only same-host WordPress.com content is used.
Non-story/meta pages (glossaries, donations, teasers, etc.) are skipped.
Password-protected bodies are detected at download time and skipped. The site
has no search API, so the small catalog is built once per crawler instance
from the pages API and kept in memory; search reads only that catalog.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Iterable
from urllib.parse import unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOST = "starvecleric.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_PAGE_FIELDS = "ID,title,URL,slug,content,parent,type"
_POST_SCAN_FIELDS = "ID,title,URL,slug,date,type"
_MAX_PAGES = 10
_CATALOG_VERSION = 1
_MIN_CATALOG = 3

# Dated WordPress post URL on this host.
_POST_PATH_RE = re.compile(r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$")

# Obvious non-novel/meta page slugs (site-level, not novel names).
_NON_NOVEL_PAGE_RE = re.compile(
    r"^(?:home|about(?:-us)?|contact|donat(?:e|ions?)?|recruitment"
    r"|complain-box|faq|glossary(?:[-_].*)?|.*-glossary"
    r"|miscellaneous|teaser-projects?|java|stuff|posted|dropped"
    r"|coming-soon|original-novel|novels?)$",
    re.IGNORECASE,
)
_NON_NOVEL_TITLE_RE = re.compile(
    r"^(?:home|about\s+us|donations?|recruitment|complain\s+box\s*/\s*faq"
    r"|glossary\b.*|miscellaneous|teaser\s+projects?|java|stuff|dropped"
    r"|coming\s+soon|original\s+novel|welcome\b.*)$",
    re.IGNORECASE,
)

# Chapter-like title/slug markers (generic).
_CHAPTER_MARK_RE = re.compile(
    r"\b(?:chapter|ch\.?\s*\d|prologue|epilogue|interlude|afterword|finale"
    r"|part\s+\d|side\s+story|extra\b)\b",
    re.IGNORECASE,
)

_VOLUME_LABEL_RE = re.compile(r"^(?:volume|arc|book|season|part)\s+\S+", re.IGNORECASE)
_BARE_CHAPTER_SECTION_RE = re.compile(r"^(?:chapter|volume)\s+\d+\s*$", re.IGNORECASE)

# Metadata extraction.
_AUTHOR_LINE_RE = re.compile(r"^(?:Raw\s+)?Author\s*[:：]\s*(.+)$", re.IGNORECASE)
_ALT_LINE_RE = re.compile(
    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?)\s*[:：]?\s*$",
    re.IGNORECASE,
)
_ALT_VALUE_RE = re.compile(
    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?)\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)

_SYN_START_RE = re.compile(
    r"^(?:synopsis|sypnosis|description|summary)\s*[:：]?\s*(.*)$", re.IGNORECASE
)
_SYN_MAX = 4000
_SYN_STOP_RE = re.compile(
    r"^(?:chapter\s+list|table\s+of\s+contents|toc|chapters?\b"
    r"|volume\s+\d+\b|read\s+online\b|links?\b|raw(?:\s+link)?\b"
    r"|glossary\b|index\b)\s*[:：]?$",
    re.IGNORECASE,
)
_SYN_SPOILER_STOP_RE = re.compile(
    r"^(?:translator['\u2019\u2018\u02bc]?s?\s+(?:synopsis|notes?)\b"
    r"|\(?\s*contains?\s+spoilers?\s*\)?\s*[:：]?\s*$)",
    re.IGNORECASE,
)
_CHAPTER_ENTRY_RE = re.compile(
    r"^(?:chapter|episode|ch)\.?\s*\d+(?:\.\d+)?(?:\s*[:.)\(\-–—].*)?\s*$",
    re.IGNORECASE,
)
_TOC_STOP_LINE_RE = re.compile(
    r"^(?:chapter\s+list|table\s+of\s+contents|toc)\s*[:：]?$", re.IGNORECASE
)

_COVER_BAD_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|"
    r"patreon|discord|paypal|button|kofi|ko-fi|buymeacoffee|"
    r"buy-me-a-coffee|donat(?:e|ion)",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)

_LOCKED_BODY_RE = re.compile(
    r"this\s+(?:content|post)\s+is\s+password[- ]protected",
    re.IGNORECASE,
)
_SHORT_LOCK_RE = re.compile(
    r"\b(?:this\s+(?:chapter|post|content)\s+is\s+(?:locked|private|for\s+members)"
    r"|members?\s+only|patreon\s+only|vip\s+only|paid\s+(?:chapter|content)"
    r"|unlock\s+(?:this|the)\s+chapter)\b",
    re.IGNORECASE,
)

_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def squash_html_text(text: str | None) -> str:
    return " ".join(unescape(text or "").split())


def norm_key(text: str | None) -> str:
    return squash_html_text(text).casefold()


def _norm_apos(text: str) -> str:
    """Normalize common Unicode apostrophes to ASCII for matching."""
    return text.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")


def _slug(text: str) -> str:
    return unquote(urlparse(text or "").path).rstrip("/").rsplit("/", 1)[-1]


def _img_url(src: str) -> str | None:
    clean = unescape((src or "").strip()).split("?")[0]
    if not clean:
        return None
    if _COVER_BAD_RE.search(clean):
        return None
    sm = _SIZE_RE.search(clean)
    if sm:
        w, h = int(sm.group(1)), int(sm.group(2))
        if w <= 200 and h <= 200:
            return None
    if re.search(r"\.(?:jpe?g|png|webp|gif)$", clean, re.IGNORECASE):
        return wp_photon_url(clean)
    return None


def _is_same_host(url: str) -> bool:
    try:
        host = (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return False
    return host in {_HOST, "www." + _HOST}


def _is_post_url(url: str) -> bool:
    try:
        p = urlparse(url or "")
    except ValueError:
        return False
    host = (p.hostname or "").lower()
    if host not in {_HOST, "www." + _HOST}:
        return False
    return bool(_POST_PATH_RE.match(p.path or ""))


def _normalize_url(url: str) -> str:
    try:
        p = urlparse(url or "")
    except ValueError:
        return (url or "").strip()
    path = p.path or "/"
    if not path.endswith("/"):
        path += "/"
    # normalize percent-encoding by unquoting then re-quoting is risky for
    # non-ASCII; instead compare on unquoted+lowercased path.
    return f"https://{_HOST}{path}"


def _url_key(url: str) -> str:
    """Case-insensitive, percent-decoded key for URL dedupe/matching."""
    try:
        p = urlparse(url or "")
    except ValueError:
        return (url or "").strip().casefold()
    path = unquote(p.path or "/")
    if not path.endswith("/"):
        path += "/"
    host = (p.hostname or "").lower()
    return f"https://{host}{path}".casefold()


def _lines_from_html(html: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|ul|ol|tr|blockquote)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    out: list[str] = []
    for raw in unescape(text).split("\n"):
        line = " ".join(raw.split())
        if line:
            out.append(line)
    return out


def _status_token(text: str) -> NovelStatus | None:
    """Map an explicit status token/label value to NovelStatus, else None."""
    t = " ".join((text or "").split()).strip().strip(".!;,")
    if not t:
        return None
    # Strip a trailing parenthesized note: "Ongoing (Updating)" -> "Ongoing".
    t = re.sub(r"\s*\([^)]*\)\s*$", "", t).strip()
    if not t:
        return None
    if re.fullmatch(r"dropped|cancelled|canceled|abandoned", t, re.IGNORECASE):
        return NovelStatus.cancelled
    if re.fullmatch(r"hiatus|on\s+hold", t, re.IGNORECASE):
        return NovelStatus.hiatus
    if re.fullmatch(r"completed?|finished|ended", t, re.IGNORECASE):
        return NovelStatus.completed
    if re.fullmatch(
        r"w\.?\s*i\.?\s*p\.?|work\s+in\s+progress|still\s+in\s+progress"
        r"|in\s+progress|ongoing|on-?going|active",
        t,
        re.IGNORECASE,
    ):
        return NovelStatus.ongoing
    return None


def _status_from_text(*parts: str) -> NovelStatus | None:
    """Detect status only from explicit signals, not arbitrary prose.

    Trusted signals: a parenthesized status marker like ``(Completed)`` or
    ``(Still in progress)``, a ``Status:`` label line, or a short standalone
    line whose whole content is a status token.
    """
    for part in parts:
        if not part:
            continue
        for raw in str(part).split("\n"):
            line = " ".join(raw.split()).strip()
            if not line:
                continue
            # Parenthesized marker (title or content line).
            for m in re.finditer(r"\(([^)]{1,48})\)", line):
                status = _status_token(m.group(1))
                if status is not None:
                    return status
            # Explicit "Status:" / "Current Status:" label.
            label = re.match(
                r"^(?:[A-Za-z][A-Za-z\s]{0,30}?status)\s*[:：]\s*(.+)$",
                line,
                re.IGNORECASE,
            )
            if label:
                status = _status_token(label.group(1))
                if status is not None:
                    return status
            # Short standalone status token/line.
            if len(line) <= 40:
                status = _status_token(line)
                if status is not None:
                    return status
    return None


def _is_meta_line(text: str) -> bool:
    return bool(
        re.match(
            r"^(?:Raw\s+)?Author\s*[:：]|^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?)\s*[:：]?"
            r"|^Available\s+in\s+Other\s+Languages?\s*[:：]?$|^Characters?\s*[:：]"
            r"|^Status\s*[:：]|^Genre\s*[:：]|^Tags?\s*[:：]|^Source\s*[:：]"
            r"|^Translator\s*[:：]|^Raws?\s*[:：]|^Current\s+Chapter\s*[:：]"
            r"|^Number\s+of\s+words\s*[:：]|^First\s+released\s*[:：]"
            r"|^TL\s*[:：]",
            text,
            re.IGNORECASE,
        )
    )


def _is_boilerplate_line(text: str) -> bool:
    low = text.casefold().strip()
    if not low:
        return True
    low_norm = _norm_apos(low)
    if low_norm.startswith(("author's box", "authors box")):
        return True
    if low_norm.startswith("editor") and len(text) < 40:
        return True
    if low_norm in {"editors", "editor", "translator", "translators"}:
        return True
    if low_norm.startswith(("( website )", "( patreon )", "( discord )")):
        return True
    if low_norm.startswith("patreon") and len(text) < 120:
        return True
    if "posted an hour early" in low or "join my discord" in low:
        return True
    if low_norm.startswith("click icon"):
        return True
    if low_norm.startswith(("donation @", "support me on")):
        return True
    if low_norm.startswith("this project is currently hosted"):
        return True
    return bool(low_norm.startswith("please click here to read"))


def _is_locked_body(html: str) -> bool:
    """True when the post/page body is a real lock gate, not story text."""
    if not html or not html.strip():
        return False
    lower = html.lower()
    if "post-password-form" in lower or "pwbox-" in lower:
        return True
    text = squash_html_text(re.sub(r"<[^>]+>", " ", html))
    if not text:
        return False
    if _LOCKED_BODY_RE.search(text):
        return True
    # Short gated notice (no real story content).
    return len(text) < 300 and bool(_SHORT_LOCK_RE.search(text))


def _extract_synopsis(soup: Any) -> str | None:
    blocks: list[tuple[str, str]] = []  # (kind, text)
    for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
        text = squash_html_text(el.get_text(" ", strip=True))
        if not text:
            continue
        has_chapter_link = False
        has_any_link = False
        for a in el.find_all("a", href=True):
            has_any_link = True
            href = str(a.get("href") or "")
            if _is_same_host(href) and (
                _is_post_url(href) or _CHAPTER_MARK_RE.search(unquote(href))
            ):
                has_chapter_link = True
                break
        if has_chapter_link:
            kind = "link"
        elif has_any_link:
            kind = "linked"
        else:
            kind = el.name
        blocks.append((kind, text))

    start_idx: int | None = None
    first_line: str | None = None
    for i, (kind, text) in enumerate(blocks):
        if kind == "link":
            continue
        m = re.search(
            r"(?:synopsis|sypnosis|description|summary)\s*[:：]\s*",
            text,
            re.IGNORECASE,
        )
        if m:
            rest = squash_html_text(text[m.end() :])
            start_idx = i
            first_line = rest
            break
        if re.match(
            r"^(?:synopsis|sypnosis|description|summary)\s*[:：]?\s*$",
            text,
            re.IGNORECASE,
        ):
            start_idx = i
            first_line = ""
            break

    collecting = start_idx is not None
    out: list[str] = []
    if collecting and first_line:
        out.append(first_line)

    if start_idx is not None:
        for kind, text in blocks[start_idx + 1 :]:
            if kind == "link":
                break
            if kind == "linked" and _CHAPTER_ENTRY_RE.match(text):
                break
            if (
                _SYN_STOP_RE.match(text)
                or _TOC_STOP_LINE_RE.match(text)
                or _SYN_SPOILER_STOP_RE.match(text)
            ):
                break
            if _CHAPTER_ENTRY_RE.match(text):
                break
            if _VOLUME_LABEL_RE.match(text) and len(text) < 60:
                break
            if _BARE_CHAPTER_SECTION_RE.match(text):
                break
            if _is_boilerplate_line(text):
                low = _norm_apos(text.casefold())
                if (
                    low.startswith(
                        (
                            "author's box",
                            "authors box",
                            "( website",
                            "( patreon",
                            "( discord",
                            "donation @",
                            "support me on",
                            "this project is currently hosted",
                            "please click here to read",
                        )
                    )
                    or "patreon" in low
                ):
                    break
                continue
            if _is_meta_line(text):
                continue
            if len(text) < 2:
                continue
            out.append(text)
            if sum(len(x) for x in out) > _SYN_MAX:
                break
    else:
        seen_meta = False
        skip_alt_value = False
        for kind, text in blocks:
            if kind == "link":
                if out:
                    break
                continue
            if kind == "linked" and _CHAPTER_ENTRY_RE.match(text):
                if out:
                    break
                continue
            if (
                _TOC_STOP_LINE_RE.match(text)
                or _SYN_STOP_RE.match(text)
                or _SYN_SPOILER_STOP_RE.match(text)
            ):
                if out:
                    break
                continue
            if _CHAPTER_ENTRY_RE.match(text):
                if out:
                    break
                continue
            if _VOLUME_LABEL_RE.match(text) and len(text) < 60:
                if out:
                    break
                continue
            if _BARE_CHAPTER_SECTION_RE.match(text):
                if out:
                    break
                continue
            if _is_boilerplate_line(text):
                if out:
                    break
                continue
            if _is_meta_line(text):
                seen_meta = True
                if re.match(
                    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?"
                    r"|Available\s+in\s+Other\s+Languages?)\s*[:：]?\s*$",
                    text,
                    re.IGNORECASE,
                ):
                    skip_alt_value = True
                continue
            if skip_alt_value:
                skip_alt_value = False
                continue
            if kind == "h1":
                continue
            if len(text) < 25 and not seen_meta and not out:
                continue
            if re.match(
                r"^\((?:W\.?\s*I\.?\s*P\.?|Ongoing|Completed|Dropped|Hiatus)\)\s*$",
                text,
                re.IGNORECASE,
            ):
                continue
            out.append(text)
            if sum(len(x) for x in out) > _SYN_MAX:
                break

    cleaned: list[str] = []
    for line in out:
        line = re.sub(
            r"^\((?:W\.?\s*I\.?\s*P\.?|Ongoing|Completed|Dropped|Hiatus)\)\s*",
            "",
            line,
            flags=re.IGNORECASE,
        ).strip()
        if not line:
            continue
        if _is_boilerplate_line(line):
            if cleaned:
                break
            continue
        cleaned.append(line)

    result = "\n".join(cleaned).strip()
    result = re.sub(
        r"\n*(?:Author['’\u02bc]?s?\s+Box|Editors?)\s*$",
        "",
        result,
        flags=re.IGNORECASE,
    ).strip()
    if len(result) < 10:
        return None
    return result[:_SYN_MAX]


class StarveClericCrawler(CrawlerTemplate):
    can_search = True
    base_url = ["https://starvecleric.wordpress.com/"]
    has_manga = False
    has_mtl = False
    language = "en"

    def initialize(self) -> None:
        self._pages_cache: list[dict[str, Any]] | None = None
        self._posts_cache: list[dict[str, Any]] | None = None
        self._page_by_url: dict[str, dict[str, Any]] | None = None
        self._page_by_id: dict[int, dict[str, Any]] | None = None
        self._post_by_url: dict[str, dict[str, Any]] | None = None
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._body_cache: dict[str, dict[str, Any]] = {}
        self._chapter_targets: dict[str, tuple[str, int]] = {}

    # -- API ------------------------------------------------------------- #

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = _API + path
        if params:
            from urllib.parse import urlencode

            url = f"{url}?{urlencode(params)}"
        return self.scraper.get_json(url) or {}

    def _fetch_pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is not None:
            return self._pages_cache
        pages: list[dict[str, Any]] = []
        for offset in range(0, _MAX_PAGES * 100, 100):
            data = self._get(
                "/posts/",
                {
                    "type": "page",
                    "number": 100,
                    "offset": offset,
                    "order": "ASC",
                    "fields": _PAGE_FIELDS,
                },
            )
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict) and p.get("URL")]
            if not batch and offset == 0:
                raise LNException(f"No pages on {_HOST}")
            pages.extend(batch)
            found = int(data.get("found") or 0)
            if not batch or len(pages) >= found or len(batch) < 100:
                break
        else:
            raise LNException(f"More than {_MAX_PAGES * 100} pages on {_HOST}")
        self._pages_cache = pages
        self._page_by_url = {}
        self._page_by_id = {}
        for p in pages:
            url = str(p.get("URL") or "")
            if url:
                self._page_by_url[_url_key(url)] = p
            pid = p.get("ID")
            if isinstance(pid, int):
                self._page_by_id[pid] = p
        return pages

    def _fetch_posts_meta(self) -> list[dict[str, Any]]:
        if self._posts_cache is not None:
            return self._posts_cache
        posts: list[dict[str, Any]] = []
        for offset in range(0, _MAX_PAGES * 100, 100):
            data = self._get(
                "/posts/",
                {
                    "number": 100,
                    "offset": offset,
                    "order": "ASC",
                    "fields": _POST_SCAN_FIELDS,
                },
            )
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict) and p.get("URL")]
            if not batch and offset == 0:
                raise LNException(f"No posts on {_HOST}")
            posts.extend(batch)
            found = int(data.get("found") or 0)
            if not batch or len(posts) >= found or len(batch) < 100:
                break
        else:
            raise LNException(f"More than {_MAX_PAGES * 100} posts on {_HOST}")
        self._posts_cache = posts
        self._post_by_url = {}
        for p in posts:
            url = str(p.get("URL") or "")
            if url:
                self._post_by_url[_url_key(url)] = p
        return posts

    def _ensure_page_maps(self) -> None:
        if self._pages_cache is None:
            self._fetch_pages()

    def _ensure_post_maps(self) -> None:
        if self._posts_cache is None:
            self._fetch_posts_meta()

    @staticmethod
    def _parent_id(page: dict[str, Any]) -> int:
        parent = page.get("parent")
        if isinstance(parent, dict):
            pid = parent.get("ID")
            return int(pid) if isinstance(pid, int) else 0
        if isinstance(parent, int):
            return parent
        return 0

    @staticmethod
    def _page_title(page: dict[str, Any]) -> str:
        title = squash_html_text(str(page.get("title") or ""))
        title = re.sub(
            r"\s*\((?:W\.?\s*I\.?\s*P\.?|Work\s+in\s+Progress)\)\s*$",
            "",
            title,
            flags=re.IGNORECASE,
        ).strip()
        return title

    @staticmethod
    def _is_meta_page(page: dict[str, Any]) -> bool:
        slug = str(page.get("slug") or "").strip().lower()
        title = squash_html_text(str(page.get("title") or ""))
        if not slug or not title:
            return True
        return bool(_NON_NOVEL_PAGE_RE.match(slug) or _NON_NOVEL_TITLE_RE.match(title))

    @staticmethod
    def _is_single_chapter_page(page: dict[str, Any]) -> bool:
        """A top-level page that is itself a chapter/prologue, not a novel index."""
        title = squash_html_text(str(page.get("title") or ""))
        slug = str(page.get("slug") or "").strip().lower()
        # Strong chapter-number pattern in title/slug.
        if re.search(
            r"\bchapter\s*\d+\b|\bch\.?\s*\d+\b|\bepisode\s*\d+\b",
            title,
            re.IGNORECASE,
        ):
            return True
        if re.search(r"(?:^|-)chapter-\d+(?:-|$)", slug):
            return True
        # Prologue/epilogue/interlude as a standalone page title (not a novel name).
        return bool(
            re.match(
                r"^(?:.*\b)?(?:prologue|epilogue|interlude|afterword)\b\s*[:\-–—]",
                title,
                re.IGNORECASE,
            )
        )

    def _is_stub_chapter(self, target_type: str, target: dict[str, Any], url: str) -> bool:
        """True when a resolved TOC target has no real chapter body (cached)."""
        content = str(target.get("content") or "")
        if not content:
            target_id = target.get("ID")
            if not isinstance(target_id, int):
                return False
            item = self._fetch_item_content(target_type, target_id)
            content = str(item.get("content") or "")
        if len(re.sub(r"<[^>]+>", " ", content).split()) < 30:
            logger.warning(
                "Skipping stub/empty chapter %s -> %s",
                url,
                target.get("URL") or url,
            )
            return True
        return False

    def _resolve_link_target(self, url: str) -> tuple[str, dict[str, Any]] | tuple[None, None]:
        """Resolve a same-host URL to ('post'|'page', item) or (None, None)."""
        if not _is_same_host(url):
            return None, None
        key = _url_key(url)
        self._ensure_post_maps()
        self._ensure_page_maps()

        post = (self._post_by_url or {}).get(key)
        if post is not None:
            if self._is_stub_chapter("post", post, url):
                return None, None
            return "post", post
        page = (self._page_by_url or {}).get(key)
        if page is not None:
            if self._is_stub_chapter("page", page, url):
                return None, None
            return "page", page

        slug = _slug(url)
        if not slug:
            return None, None

        # Dated post URLs: resolve only against posts.
        if _is_post_url(url):
            post_matches = [
                p for p in (self._posts_cache or []) if str(p.get("slug") or "") == slug
            ]
            if len(post_matches) == 1:
                post_match = post_matches[0]
                if self._is_stub_chapter("post", post_match, url):
                    return None, None
                return "post", post_match
            if len(post_matches) > 1:
                logger.warning("Ambiguous post slug %r for URL %s; skipping", slug, url)
            return None, None

        # Page URLs: resolve against pages first, then fall back to a unique
        # post slug match (some TOC links use a stale page-style path while the
        # actual content is a dated post).
        page_matches = [p for p in (self._pages_cache or []) if str(p.get("slug") or "") == slug]
        if len(page_matches) == 1:
            page_match = page_matches[0]
            if self._is_stub_chapter("page", page_match, url):
                return None, None
            return "page", page_match
        if len(page_matches) > 1:
            logger.warning("Ambiguous page slug %r for URL %s; skipping", slug, url)
            return None, None

        post_matches = [p for p in (self._posts_cache or []) if str(p.get("slug") or "") == slug]
        if len(post_matches) == 1:
            post_match = post_matches[0]
            if self._is_stub_chapter("post", post_match, url):
                return None, None
            logger.info("Resolved stale page-style link via post slug %r: %s", slug, url)
            return "post", post_match
        if len(post_matches) > 1:
            logger.warning("Ambiguous post slug %r for URL %s; skipping", slug, url)
        return None, None

    def _is_novel_index_page(self, page: dict[str, Any]) -> bool:
        if self._parent_id(page):
            return False
        if self._is_meta_page(page):
            return False
        if self._is_single_chapter_page(page):
            return False
        links = self._extract_chapter_links(str(page.get("content") or ""), page)
        return len(links) >= 1

    def _extract_chapter_links(
        self,
        html: str,
        novel_page: dict[str, Any],
    ) -> list[tuple[str, str, str | None, str, int]]:
        """Return (url, title, volume_label, target_type, target_id) in TOC order."""
        soup = self.scraper.make_soup(html or "")
        self._ensure_page_maps()
        self._ensure_post_maps()

        novel_url_key = _url_key(str(novel_page.get("URL") or ""))
        novel_id = novel_page.get("ID")
        novel_slug = str(novel_page.get("slug") or "").strip().lower()
        novel_path_prefix = f"/{novel_slug}/" if novel_slug else None

        seen: set[str] = set()
        items: list[tuple[str, str, str | None, str, int]] = []
        current_volume: str | None = None

        for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "div"]):
            a_tags = el.find_all("a", href=True)
            text = squash_html_text(el.get_text(" ", strip=True))

            if not a_tags and text:
                if len(text) <= 80 and (
                    _VOLUME_LABEL_RE.match(text) or _BARE_CHAPTER_SECTION_RE.match(text)
                ):
                    current_volume = text
                continue

            for a in a_tags:
                href = str(a.get("href") or "").strip()
                if not href or href.startswith("#"):
                    continue
                if not _is_same_host(href):
                    continue

                key = _url_key(href)
                if key == novel_url_key:
                    continue
                if key in seen:
                    continue

                kind, target = self._resolve_link_target(href)
                if kind is None or target is None:
                    continue

                target_id = target.get("ID")
                if not isinstance(target_id, int):
                    continue
                if target_id == novel_id:
                    continue

                if kind == "page":
                    if self._is_meta_page(target):
                        continue
                    # Skip other top-level novel index pages linked by accident.
                    if not self._parent_id(target) and not self._is_single_chapter_page(target):
                        # A top-level non-chapter page is likely a novel/meta index;
                        # only accept it if it sits under this novel's path.
                        target_path = unquote(urlparse(str(target.get("URL") or "")).path)
                        if not (novel_path_prefix and target_path.startswith(novel_path_prefix)):
                            continue
                    target_path = unquote(urlparse(str(target.get("URL") or "")).path)
                    is_child = self._parent_id(target) != 0
                    is_under_novel = bool(
                        novel_path_prefix and target_path.startswith(novel_path_prefix)
                    )
                    is_chapter_like = self._is_single_chapter_page(target)
                    if not (is_child or is_under_novel or is_chapter_like):
                        link_text = squash_html_text(a.get_text(" ", strip=True))
                        if not _CHAPTER_MARK_RE.search(link_text):
                            continue

                label = squash_html_text(a.get_text(" ", strip=True))
                if not label:
                    label = squash_html_text(str(target.get("title") or ""))
                if not label:
                    continue

                seen.add(key)
                target_url = str(target.get("URL") or _normalize_url(href))
                items.append((target_url, label, current_volume, kind, target_id))

        return items

    def _fetch_item_content(self, target_type: str, target_id: int) -> dict[str, Any]:
        """Fetch full content for a page/post by numeric ID."""
        cache_key = f"{target_type}:{target_id}"
        cached = self._body_cache.get(cache_key)
        if cached is not None:
            return cached
        # The /posts/{id} endpoint works for both posts and pages on WP.com.
        data = self._get(
            f"/posts/{target_id}",
            {"fields": "ID,title,URL,slug,content,type,password"},
        )
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Content not found for {target_type} {target_id}")
        self._body_cache[cache_key] = data
        return data

    def _is_password_protected(self, item: dict[str, Any]) -> bool:
        content = str(item.get("content") or "")
        return bool(item.get("password")) or "post-password-form" in content.lower()

    def _page_cover(self, soup: Any) -> str | None:
        for img in soup.find_all("img"):
            src = str(
                img.get("data-src")
                or img.get("data-lazy-src")
                or img.get("data-orig-file")
                or img.get("src")
                or ""
            )
            url = _img_url(src)
            if url:
                return url
        return None

    def _page_author(self, page: dict[str, Any], soup: Any) -> str | None:
        lines = _lines_from_html(str(page.get("content") or ""))
        for line in lines[:40]:
            m = _AUTHOR_LINE_RE.match(line)
            if m:
                value = squash_html_text(m.group(1))
                value = re.sub(r"^by\s+", "", value, flags=re.IGNORECASE).strip()
                if value and value.casefold() not in {
                    "n/a",
                    "na",
                    "none",
                    "unknown",
                    "-",
                }:
                    return value
        # Fallback: a standalone line that looks like "Name (English Name)" after title
        # is sometimes the author (e.g. Crazy Lich page) - skip, too ambiguous.
        return None

    def _status_from_title_and_content(self, page: dict[str, Any]) -> NovelStatus | None:
        title = squash_html_text(str(page.get("title") or ""))
        lines = _lines_from_html(str(page.get("content") or ""))[:15]
        return _status_from_text(title, "\n".join(lines))

    def _page_alt_titles(self, soup: Any) -> list[str]:
        alts: list[str] = []
        lines = _lines_from_html(str(soup))
        for i, line in enumerate(lines):
            m = _ALT_VALUE_RE.match(line)
            if m:
                value = squash_html_text(m.group(1))
                if value:
                    alts.extend(
                        [
                            squash_html_text(x)
                            for x in re.split(r"\s*/\s*|\s*;\s*", value)
                            if squash_html_text(x)
                        ]
                    )
                continue
            if _ALT_LINE_RE.match(line):
                for nxt in lines[i + 1 : i + 3]:
                    if not nxt or _is_meta_line(nxt) or _SYN_START_RE.match(nxt):
                        break
                    if len(nxt) > 250:
                        break
                    alts.extend(
                        [
                            squash_html_text(x)
                            for x in re.split(r"\s*/\s*|\s*;\s*", nxt)
                            if squash_html_text(x)
                        ]
                    )
                break
        seen: set[str] = set()
        out: list[str] = []
        for a in alts:
            key = a.casefold()
            if key and key not in seen:
                seen.add(key)
                out.append(a)
        return out

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        novels: list[dict[str, Any]] = []
        for page in self._fetch_pages():
            if not self._is_novel_index_page(page):
                continue
            soup = self.scraper.make_soup(str(page.get("content") or ""))
            title = self._page_title(page)
            if not title:
                continue
            status = self._status_from_title_and_content(page)
            novels.append(
                {
                    "title": title,
                    "url": str(page.get("URL") or ""),
                    "slug": str(page.get("slug") or ""),
                    "cover": self._page_cover(soup),
                    "author": self._page_author(page, soup),
                    "status": status.value if status else None,
                }
            )
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels on {self.base_url[0]}")
        return novels

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _catalog_results(self) -> list[SearchResult]:
        out: list[SearchResult] = []
        for item in self._catalog():
            info = ""
            status_val = item.get("status")
            if isinstance(status_val, str) and status_val:
                try:
                    info = NovelStatus(status_val).value
                except ValueError:
                    info = status_val
            out.append(
                SearchResult(
                    title=str(item["title"]),
                    url=str(item["url"]),
                    info=info,
                    cover=item.get("cover") or None,
                )
            )
        return out

    def search(self, query: str) -> Iterable[SearchResult]:
        q = norm_key(query)
        if not q:
            return []
        tokens = [t for t in q.split() if t]
        if not tokens:
            return []
        results: list[SearchResult] = []
        for item in self._catalog_results():
            hay = norm_key(item.title)
            if all(t in hay for t in tokens):
                results.append(item)
        return results

    def _find_page(self, url: str) -> dict[str, Any] | None:
        self._ensure_page_maps()
        key = _url_key(url)
        page = (self._page_by_url or {}).get(key)
        if page is not None:
            return page

        want_slug = _slug(url)
        if want_slug:
            # Try exact URL match by slug+path is already done via key; fallback to
            # unique slug match among pages.
            matches = [
                p for p in (self._pages_cache or []) if str(p.get("slug") or "") == want_slug
            ]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                # Ambiguous slug: prefer one whose URL path matches best.
                want_path = unquote(urlparse(url).path).rstrip("/").casefold()
                for p in matches:
                    p_path = unquote(urlparse(str(p.get("URL") or "")).path).rstrip("/").casefold()
                    if p_path == want_path:
                        return p
                logger.warning("Ambiguous page slug %r for %s", want_slug, url)
                return None

        return None

    def _fetch_page_by_slug(self, slug: str) -> dict[str, Any] | None:
        if not slug:
            return None
        from urllib.parse import quote

        data = self._get(
            f"/posts/slug:{quote(slug, safe='')}",
            {"type": "page", "fields": _PAGE_FIELDS},
        )
        if isinstance(data, dict) and data.get("ID"):
            return data
        return None

    def _child_pages(self, parent_id: int) -> list[dict[str, Any]]:
        self._ensure_page_maps()
        children = [p for p in (self._pages_cache or []) if self._parent_id(p) == parent_id]

        # Stable order: by slug numeric hint, then title, then ID.
        def sort_key(p: dict[str, Any]) -> tuple[int, int, str, int]:
            slug = str(p.get("slug") or "")
            m = re.search(r"(\d+)(?!.*\d)", slug)
            num = int(m.group(1)) if m else 10**9
            # Prefer chapter-number-like slugs.
            has_num = 0 if m else 1
            return (
                has_num,
                num,
                squash_html_text(str(p.get("title") or "")).casefold(),
                int(p.get("ID") or 0),
            )

        children.sort(key=sort_key)
        return children

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        page = self._find_page(self._novel_url)
        if not page:
            page = self._fetch_page_by_slug(_slug(self._novel_url))
        if not page:
            raise LNException(f"No novel page found for {self._novel_url}")

        content = str(page.get("content") or "")
        soup = self.scraper.make_soup(content)

        title = self._page_title(page)
        if not title:
            raise LNException(f"Novel page has no title: {self._novel_url}")
        self._novel.title = title
        self._novel.author = self._page_author(page, soup) or ""
        self._novel.cover_url = self._page_cover(soup) or ""
        self._novel.synopsis = _extract_synopsis(soup) or ""

        alts = self._page_alt_titles(soup)
        # Drop alt titles that are just the novel title.
        title_norm = norm_key(title)
        alts = [a for a in alts if norm_key(a) != title_norm]
        if alts:
            self._novel.alternative_titles = alts

        status = self._status_from_title_and_content(page)
        if status is not None:
            self._novel.status = status

        links = self._extract_chapter_links(content, page)

        # Supplement with on-site child pages not already linked in TOC.
        seen_keys = {_url_key(u) for u, _, _, _, _ in links}
        seen_target_ids = {cid for _, _, _, _, cid in links}
        seen_chapter_nums: set[int] = set()
        for u, _, _, _, _ in links:
            m = re.search(r"(?<![a-z])ch(?:apter)?[-_]?(\d+)(?!\d)", _slug(u), re.IGNORECASE)
            if m:
                seen_chapter_nums.add(int(m.group(1)))
        novel_id = page.get("ID")
        if isinstance(novel_id, int):
            extra: list[tuple[str, str, str | None, str, int]] = []
            for child in self._child_pages(novel_id):
                child_url = str(child.get("URL") or "")
                child_key = _url_key(child_url)
                if not child_url or child_key in seen_keys:
                    continue
                if self._is_meta_page(child):
                    continue
                child_title = squash_html_text(str(child.get("title") or ""))
                if not child_title:
                    continue
                child_id = child.get("ID")
                if not isinstance(child_id, int):
                    continue
                if child_id in seen_target_ids:
                    continue
                child_slug = str(child.get("slug") or "")
                cm = re.search(
                    r"(?<![a-z])chapter[-_]?(\d+)(?!\d)",
                    child_slug,
                    re.IGNORECASE,
                )
                if cm and int(cm.group(1)) in seen_chapter_nums:
                    continue
                seen_keys.add(child_key)
                seen_target_ids.add(child_id)
                extra.append((child_url, child_title, None, "page", child_id))
            if extra:
                logger.info(
                    "Added %d child page(s) not linked in TOC for %s",
                    len(extra),
                    self._novel_url,
                )
                links.extend(extra)

        if not links:
            raise LNException(f"No on-site chapter links found for {self._novel_url}")

        # Build volumes in order of first appearance.
        vol_ids: dict[str, int] = {}
        volumes: list[Volume] = []

        def ensure_volume(label: str | None) -> int:
            key = label or "__default__"
            if key in vol_ids:
                return vol_ids[key]
            vid = len(volumes) + 1
            vol_ids[key] = vid
            vol_title = label or self._novel.title
            volumes.append(Volume(id=vid, title=vol_title))
            return vid

        for url, ch_title, vol_label, _kind, _cid in links:
            vid = ensure_volume(vol_label)
            self._novel.chapters.append(
                Chapter(
                    id=len(self._novel.chapters) + 1,
                    url=url,
                    title=ch_title,
                    volume=vid,
                )
            )

        # Drop a trailing empty "default" volume title in favor of novel title was
        # already handled; keep volumes as-is.
        self._novel.volumes = volumes

        # Store resolved chapter targets for download (id/type) by URL key.
        self._chapter_targets = {}
        for url, _title, _vol, kind, cid in links:
            self._chapter_targets[_url_key(url)] = (kind, cid)

        self._novel_url = str(page.get("URL") or self._novel_url)
        novel.url = self._novel_url

        if not self._novel.chapters:
            raise LNException(f"No readable chapters found for {self._novel_url}")

    def _resolve_chapter_target(self, chapter: Chapter) -> tuple[str, int]:
        key = _url_key(chapter.url or "")
        targets = getattr(self, "_chapter_targets", None)
        if not isinstance(targets, dict):
            targets = {}
            self._chapter_targets = targets
        target = targets.get(key)
        if isinstance(target, tuple) and len(target) == 2:
            kind_cached, id_cached = target
            if isinstance(kind_cached, str) and isinstance(id_cached, int):
                return kind_cached, id_cached

        # Fallback: resolve URL (works when called outside read_novel).
        kind, item = self._resolve_link_target(chapter.url or "")
        if kind is None or item is None:
            raise LNException(f"Cannot resolve chapter target: {chapter.url}")
        item_id = item.get("ID")
        if not isinstance(item_id, int):
            raise LNException(f"Chapter target has no ID: {chapter.url}")
        self._chapter_targets[key] = (kind, item_id)
        return kind, item_id

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        kind, target_id = self._resolve_chapter_target(chapter)
        item = self._fetch_item_content(kind, target_id)
        content = str(item.get("content") or "")

        if self._is_password_protected(item) or _is_locked_body(content):
            raise LNException(chapter.url)

        soup = self.scraper.make_soup(content)
        body = soup.body or soup

        # Drop common WP.com junk.
        for junk in body.select(
            ".sharedaddy, .jp-relatedposts, .wpcnt, #jp-post-flair, "
            ".wp-block-buttons, .wp-block-jetpack-subscriptions, "
            ".wp-block-post-navigation-link, nav"
        ):
            junk.decompose()

        # Remove nav-only paragraphs/blocks (Previous/Next/TOC links).
        nav_re = re.compile(
            r"^(?:[<«\[]+\s*)?"
            r"(?:previous(?:\s+chapter)?|prev(?:ious)?|next(?:\s+chapter)?"
            r"|table\s+of\s+contents?|toc|index|home|back)"
            r"(?:\s*[|/>\]»]+\s*"
            r"(?:previous(?:\s+chapter)?|prev(?:ious)?|next(?:\s+chapter)?"
            r"|table\s+of\s+contents?|toc|index|home|back|chapter\s+\S+.*))*"
            r"(?:\s*[>\]»]+)?\s*$",
            re.IGNORECASE,
        )
        for el in list(body.find_all(["p", "div", "span", "h6"])):
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if nav_re.match(text):
                el.decompose()
                continue
            # Links-only nav blocks like "Table of Content | Next Chapter".
            links = el.find_all("a")
            if links:
                remainder = text
                for a in links:
                    remainder = remainder.replace(
                        squash_html_text(a.get_text(" ", strip=True)), " "
                    )
                remainder = re.sub(r"[\s|/<>«»\[\]\-–—]+", " ", remainder).strip()
                if not remainder:
                    # If it's purely navigation links, remove.
                    link_text = " ".join(
                        squash_html_text(a.get_text(" ", strip=True)) for a in links
                    ).casefold()
                    if re.search(
                        r"\b(?:previous|prev|next|table of content|toc|index|home)\b",
                        link_text,
                    ):
                        el.decompose()

        # Remove obvious "click here to read..." / hosted-elsewhere promos.
        for el in list(body.find_all(["p", "div"])):
            text = squash_html_text(el.get_text(" ", strip=True)).casefold()
            if not text:
                continue
            if text.startswith("this project is currently hosted"):
                el.decompose()
                continue
            if text.startswith("please click here to read"):
                el.decompose()
                continue

        return self.cleaner.extract_contents(body)
