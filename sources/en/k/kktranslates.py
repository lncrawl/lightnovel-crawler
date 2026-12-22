"""kktranslates.home.blog (KK Translates) — human fan translations of Chinese web novels.

WordPress.com blog read through the public API (``WordPressComBlogTemplate``). Each novel
is a category; the first post of a category is its intro post ("<Title> by <author>"), whose
labelled paragraphs (Raws, Status in COO, Synopsis) and cover image give the metadata and
which is not a chapter. The ``/novels/`` page sections (In Progress / Complete / Dropped),
read through the wp/v2 API page content, override the original-work status for the
translation itself.

Chapters locked behind a password (Google Drive pointers) are skipped. Body boilerplate
removed: the repost banner, the "read this from kktranslates" watermark, the
support-the-author block and the Table-of-Contents navigation line. The translator's own
notes ("KK has something to say: ...") are kept.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import unquote, urlparse

from slugify import slugify

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_API_V2 = "https://public-api.wordpress.com/wp/v2/sites/"
# A chapter post that only points at a password-locked Google Drive file.
_DRIVE_RE = re.compile(r"directed to google\s?drive", re.IGNORECASE)
# Boilerplate paragraphs: repost banner, watermark, support-the-author block.
_DROP_PARA_RE = re.compile(
    r"read this from kk"
    r"|please support the translator and read this from$"
    r"|reading it elsewhere, this translation was stolen"
    r"|kktranslates\(\.\)home\(\.\)blog"
    r"|^read from https://kktranslates\.home\.blog/?$"
    r"|please support the author and purchase the original"
    r"|do not repost or redistribute"
    r"|notice:\s*please do not (retranslate|repost)",
    re.IGNORECASE,
)
_DROP_MAX = 600
_NAV_WORDS = {"chapter", "table", "of", "contents", "previous", "next", "prev", "toc"}
_CH_NO_RE = re.compile(r"\bCH\s*(\d+(?:\.\d+)?)(?:\s*[-–]\s*\d+)?\s*$", re.IGNORECASE)
_LABEL_AHEAD = r"(?:Synopsis|Chapter List|Status in COO|Raws|Acronym|Title|Name|Author)\s*:"
_STATUS_AHEAD = r"(?:Synopsis|Chapter List|Raws|Acronym)\s*:"
_SYN_STOP_RE = re.compile(
    r"^(?:Chapter List|Status in COO|Raws|Name|Title|Author|Acronym)\s*:"
    r"|^Chapter List\b"
)
_SEPARATOR_RE = re.compile(r"^[\s\*•·\-—…\.✨]+$")


def _is_nav(text: str) -> bool:
    """A navigation-only line such as "< Chapter 25 > < Table of Contents > < Chapter 26 >"."""
    if len(text) > 120:
        return False
    toks = re.findall(r"[a-z]+|\d+", text.lower())
    return bool(toks) and all(t.isdigit() or t in _NAV_WORDS for t in toks)


def _text_of(html: str) -> str:
    return " ".join(html.split())


_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file."""
    clean = url.split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


class KKTranslatesCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://kktranslates.home.blog/"]
    language = "en"
    non_novel_re = re.compile(r"^(announcements|uncategorized|no-category)$")
    locked_re = _DRIVE_RE
    # Search comes from WordPressComCatalogMixin; novels have no menu
    # page of their own on the home page, so they are listed at their category URL.
    category_fallback = True
    catalog_info = NovelStatus.unknown.value
    _intro_by_slug: dict[str, dict[str, Any]]

    def initialize(self) -> None:
        self._intro_by_slug = {}

    def _categories(self) -> list[dict[str, Any]]:
        # Every novel here has an intro post plus at least one chapter, so a
        # category with a single post cannot contain a chapter (its translation
        # was removed, leaving only the intro).
        return [c for c in super()._categories() if c.get("post_count", 0) > 1]

    def _menu_pages(self) -> dict[str, str]:
        # The blog HTML sits behind a bot wall that rejects the scraper while the
        # public API answers; novels are listed by category URL either way.
        try:
            return super()._menu_pages()
        except Exception as e:  # noqa: BLE001 -- catalog falls back to category URLs when the home page cannot be read
            logger.info("No home menu pages: %s", e)
            return {}

    # -- novel --------------------------------------------------------- #

    def novel_key(self, post: dict[str, Any]) -> str | None:
        """The novel category name, or None for non-chapter posts.

        The category's intro post (it carries a "Chapter List" plus the Raws /
        Status labels) is stashed for metadata and is not a chapter.
        """
        novel_terms = [
            t
            for t in (post.get("categories") or {}).values()
            if not self.non_novel_re.match(t.get("slug") or "")
        ]
        if not novel_terms:
            return None
        if self._is_intro(post):
            for t in novel_terms:
                self._intro_by_slug[t["slug"]] = post
            return None
        return unescape(novel_terms[0]["name"]).strip()

    def _is_intro(self, post: dict[str, Any]) -> bool:
        text = self.make_soup(post.get("content") or "").get_text(" ", strip=True)
        return bool(
            re.search(r"\bChapter List\b", text)
            and re.search(r"\bStatus in COO\b|\bRaws\s*:", text)
        )

    def _read_novel(self, novel: Novel) -> None:
        if not self._novel_term():
            self._resolve_by_slug()
        super()._read_novel(novel)
        self.translators = ["KK Translates"]
        slug = unquote(self.novel_url.rstrip("/").rsplit("/", 1)[-1])
        intro = self._intro_by_slug.get(slug)
        if intro is not None:
            self._parse_intro(intro)
        self._order_chapters()

    def _resolve_by_slug(self) -> None:
        """A pasted intro-post (or chapter) URL: resolve its category, then read by category."""
        slug = unquote(self.novel_url.rstrip("/").rsplit("/", 1)[-1])
        if not slug:
            return
        host = urlparse(self.home_url).netloc
        try:
            post = self.get_json(f"{_API}{host}/posts/slug:{slug}") or {}
        except Exception as e:  # noqa: BLE001 -- best-effort URL resolution: fall back to the category match in the template
            logger.info("No post for slug %s: %s", slug, e)
            return
        terms = [
            t
            for t in (post.get("categories") or {}).values()
            if not self.non_novel_re.match(t.get("slug") or "")
        ]
        if not terms or not post.get("ID"):
            return
        self._intro_by_slug[terms[0]["slug"]] = post
        self.novel_url = f"{self.home_url}category/{terms[0]['slug']}/"

    def _order_chapters(self) -> None:
        """Reading order by the CH number in the title, when every title carries a distinct one."""
        keys: list[float] = []
        for ch in self.chapters:
            m = _CH_NO_RE.search(ch.title or "")
            if m is None:
                return
            keys.append(float(m.group(1)))
        if len(set(keys)) != len(keys):
            return
        self.chapters = [ch for _, ch in sorted(zip(keys, self.chapters, strict=True))]
        for i, ch in enumerate(self.chapters, 1):
            ch.id = i

    def _parse_intro(self, post: dict[str, Any]) -> None:
        soup = self.make_soup(post.get("content") or "")
        img = soup.select_one("img")
        if img:
            url = _photon(self.image_url(img) or "")
            if url and "blank.jpg" not in url:
                self.novel_cover = url

        lines = [_text_of(x) for x in soup.get_text("\n").split("\n")]
        flat = " ".join(x for x in lines if x)

        def field(label: str, ahead: str) -> str:
            m = re.search(
                rf"\b{label}\s*:\s*(.+?)(?=\s+{ahead}|\s+{ahead[:-1]}\b|$)",
                flat,
                re.IGNORECASE,
            )
            return m.group(1).strip() if m else ""

        author = field("Author", _LABEL_AHEAD)
        if not author:
            raw_title = unescape(post.get("title") or "")
            m = re.search(r"\s+by\s+(.+?)\s*$", raw_title, re.IGNORECASE)
            author = m.group(1).strip() if m else ""
        if author and len(author) <= 60:
            self.novel_author = author

        name = field("Name", _LABEL_AHEAD) or field("Title", _LABEL_AHEAD)
        alternatives: list[str] = []
        paren = re.search(r"\(([^()]*)\)", name)
        if paren and paren.group(1).strip():
            alternatives.append(paren.group(1).strip())
        elif name and slugify(name) != slugify(self.novel_title):
            alternatives.append(name)
        if alternatives:
            self.alternative_titles = alternatives

        status = self._coo_status(field("Status in COO", _STATUS_AHEAD))
        if status is not None:
            self.status = status
        listed = self._novels_page_status(post.get("URL") or "")
        if listed is not None:
            self.status = listed

        blurb: list[str] = []
        in_synopsis = False
        for p in soup.find_all("p"):
            text = _text_of(p.get_text(" ", strip=True))
            if not text:
                continue
            if not in_synopsis:
                if re.match(r"Synopsis\b", text):
                    in_synopsis = True
                    rest = re.sub(r"^Synopsis\s*(?:\([^)]*\))?\s*:\s*", "", text).strip()
                    if rest:
                        blurb.append(rest)
                continue
            if _SYN_STOP_RE.match(text):
                break
            if not _SEPARATOR_RE.match(text):
                blurb.append(text)
        if blurb:
            self.novel_synopsis = "\n".join(blurb)

    @staticmethod
    def _coo_status(value: str) -> NovelStatus | None:
        low = value.lower()
        if "complete" in low:
            return NovelStatus.completed
        if "ongoing" in low or "in progress" in low:
            return NovelStatus.ongoing
        if "hiatus" in low:
            return NovelStatus.hiatus
        return None

    def _novels_page_status(self, intro_url: str) -> NovelStatus | None:
        """Section of the /novels/ page linking this novel's intro post, if any."""
        if not intro_url:
            return None
        content = self._novels_page_content()
        if not content:
            return None
        wanted = intro_url.rstrip("/")
        section: NovelStatus | None = None
        for p in content.find_all("p"):
            text = _text_of(p.get_text(" ", strip=True)).lower()
            if "dropped" in text and len(text) < 40:
                section = NovelStatus.cancelled
            elif "in progress" in text and len(text) < 40:
                section = NovelStatus.ongoing
            elif text.startswith("complete") and len(text) < 60:
                section = NovelStatus.completed
            for a in p.select("a[href]"):
                if str(a["href"]).split("?")[0].rstrip("/") == wanted:
                    return section
        return None

    def _novels_page_content(self) -> PageSoup | None:
        """The /novels/ page body: wp/v2 API content first, the HTML page as fallback."""
        host = urlparse(self.home_url).netloc
        try:
            data = self.get_json(f"{_API_V2}{host}/pages?slug=novels&_fields=slug,content")
        except Exception as e:  # noqa: BLE001 -- best-effort metadata: fall back to the HTML page, then to None
            logger.info("No /novels/ page via API: %s", e)
            data = None
        pages = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
        for page in pages:
            content = page.get("content") if isinstance(page, dict) else None
            rendered = content.get("rendered") if isinstance(content, dict) else content
            if rendered:
                return self.make_soup(str(rendered))
        try:
            soup = self.get_soup(f"{self.home_url}novels/")
        except Exception as e:  # noqa: BLE001 -- best-effort metadata: the COO status already parsed stays in place
            logger.info("No /novels/ page: %s", e)
            return None
        return soup.select_one("div.entry-content") or soup

    # -- chapter ------------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        for p in list(soup.body.find_all("p")):
            text = _text_of(p.get_text(" ", strip=True))
            if (
                text
                and (len(text) <= _DROP_MAX and _DROP_PARA_RE.search(text))
                or text
                and _is_nav(text)
            ):
                p.extract()
        return "".join(str(c) for c in soup.body.contents)
