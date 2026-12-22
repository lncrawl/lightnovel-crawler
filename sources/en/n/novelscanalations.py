"""novelscanalations.wordpress.com (Novel Scanalations): WordPress.com blog of
English fan translations of Chinese web/light novels.

Route: WordPress.com public API (wordpress_com). Each novel is a category and its
chapters are the posts in that category, oldest first. Novel metadata (cover,
status, synopsis, author, original title) comes from the matching WordPress
page (``/posts/slug:<slug>?type=page``) whose slug matches the category.

Some index pages link later chapters to Buy Me a Coffee; those chapters exist
on-site only as short teaser posts whose full text is off-site, so they are
skipped (logged as locked). One Jetpack-subscription-locked post is likewise
skipped. Chapters 1-44 of Di Wang Gong Lue are not hosted on this site.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from lncrawl.core.models import Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import (
    _API,
    _NON_NOVEL_RE,
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

logger = logging.getLogger(__name__)

_HOST = "novelscanalations.wordpress.com"

# Meta/non-chapter posts that may live in a novel category.
_META_TITLE_RE = re.compile(
    r"^(?:announcement|notice|vote\b|poll\b|schedule\b|illustration|fan\s*art|"
    r"recruit(?:ment)?\b|hiatus\b|drop(?:ped)?\b|discontinued\b)",
    re.IGNORECASE,
)

# "<ACRONYM> Chapter - 1" / "<ACRONYM> Extra - 5" -> "Chapter - 1" / "Extra - 5".
_PREFIX_RE = re.compile(
    r"^[A-Z0-9]{2,30}\s+"
    r"(?=(?:Chapter|Extra|Prologue|Epilogue|Interlude|Side\s*Story|Finale?"
    r"|Afterword|Part|Episode|Vol(?:ume)?\.?)\b)"
)

_JETPACK_PAYWALL_RE = re.compile(
    r"subscribe to keep reading|become a paid subscriber|paid subscriber to get access",
    re.IGNORECASE,
)
# Teaser posts: body cuts off and tells the reader to buy the rest off-site.
_TEASER_RE = re.compile(r"read the rest of (?:the |this )?chapter\b", re.IGNORECASE)
_TEASER_MAX_TEXT_LEN = 4000  # real chapters on this site are much longer

# Site boilerplate / labels that must not leak into the synopsis.
_SYN_SKIP_RE = re.compile(
    r"^(?:subscription|status|chinese novel,?\s*english translation)\s*:?\s*$",
    re.IGNORECASE,
)
_STATUS_LINE_RE = re.compile(r"^status\s*:\s*(.+)$", re.IGNORECASE)

_CJK_PAREN_RE = re.compile(r"[\(（]([^\)）]*[\u4e00-\u9fff][^\)）]*)[\)）]")
_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _photon(url: str) -> str:
    """WordPress.com uploads may 403 on the blog host; Photon serves the same file."""
    clean = unescape(url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return clean
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _parse_status(text: str) -> NovelStatus | None:
    t = (text or "").strip().lower()
    if not t:
        return None
    if re.search(r"\b(?:completed?|finished|ended)\b", t):
        return NovelStatus.completed
    if re.search(r"\b(?:ongoing|on-?going|in\s*progress|active)\b", t):
        return NovelStatus.ongoing
    if re.search(r"\b(?:hiatus|on\s*hold|paused)\b", t):
        return NovelStatus.hiatus
    if re.search(r"\b(?:dropped|cancelled|canceled|discontinued|abandoned)\b", t):
        return NovelStatus.cancelled
    return None


class NovelScanalationsCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://novelscanalations.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL_RE

    def _menu_pages(self) -> dict[str, str]:
        """Novels are listed at their category URLs, not menu page URLs."""
        return {}

    def _page_for(self, cat: dict[str, Any], pages: dict[str, str]) -> str:
        """Novel page is the category URL, which chapter posts are read by."""
        return f"{self.home_url}category/{cat['slug']}/"

    def _build_catalog(self) -> list[dict[str, str]]:
        """Build the novel catalog from WordPress.com categories (one API call)."""
        pages = self._menu_pages()
        out: list[dict[str, str]] = []
        for c in self._categories():
            url = self._page_for(c, pages)
            if not url:
                continue
            out.append({"title": unescape(c["name"]).strip(), "url": url})
        if not out:
            raise LNException("Novel catalog is empty")
        return out

    def _catalog_rows(self) -> list[dict[str, str]]:
        return self._build_catalog()

    def _catalog(self) -> list[SearchResult]:
        return [SearchResult(title=row["title"], url=row["url"]) for row in self._catalog_rows()]

    def novel_key(self, post: dict[str, Any]) -> str | None:
        title = (post.get("title") or "").strip()
        if _META_TITLE_RE.search(title) and not re.search(
            r"\b(?:chapter|extra|prologue|epilogue|interlude|part|episode)\b|\d+",
            title,
            re.IGNORECASE,
        ):
            return None
        cats = [
            c
            for c in (post.get("categories") or {}).values()
            if not self.non_novel_re.match(c.get("slug", ""))
        ]
        if not cats:
            return None
        return unescape(cats[0]["name"]).strip() or None

    def _is_locked(self, post: dict[str, Any]) -> bool:
        if super()._is_locked(post):
            return True
        content = post.get("content") or ""
        if "jetpack-paywall" in content:
            return True
        soup = self.make_soup(content)
        text = soup.get_text(" ", strip=True)
        if _JETPACK_PAYWALL_RE.search(text):
            return True
        # Off-site teaser/placeholder: short post pointing to Buy Me a Coffee for the rest.
        return len(text) < _TEASER_MAX_TEXT_LEN and _TEASER_RE.search(text) is not None

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        for ch in self.chapters:
            title = " ".join(ch.title.split())
            m = _PREFIX_RE.match(title)
            if m:
                title = title[m.end() :].strip() or title
            ch.title = title
        self._sort_chapters()
        self._apply_page_metadata()

    def _sort_chapters(self) -> None:
        if len(self.chapters) < 2:
            return

        def key(ch: Any) -> tuple[int, float, int]:
            title = ch.title or ""
            kind = 0
            if re.search(r"\bprologue\b", title, re.IGNORECASE):
                kind = -2
            elif re.search(r"\b(?:epilogue|afterword|finale)\b", title, re.IGNORECASE):
                kind = 2
            elif re.search(r"\b(?:extra|side\s*story|interlude|special)\b", title, re.IGNORECASE):
                kind = 1
            m = re.search(r"(\d+(?:\.\d+)?)", title)
            num = float(m.group(1)) if m else float("inf")
            return (kind, num, ch.id)

        self.chapters.sort(key=key)
        for i, ch in enumerate(self.chapters, 1):
            ch.id = i

    # -- page metadata ----------------------------------------------------- #

    def _page_slug(self) -> str | None:
        segs = [s for s in urlparse(getattr(self, "novel_url", "") or "").path.split("/") if s]
        if len(segs) >= 2 and segs[-2] == "category":
            return unquote(segs[-1])
        return None

    def _fetch_novel_page(self) -> dict[str, Any] | None:
        slug = self._page_slug()
        if not slug:
            return None
        host = urlparse(self.home_url).netloc or _HOST
        url = (
            f"{_API}{host}/posts/slug:{quote(slug, safe='')}"
            "?type=page&fields=ID,title,URL,content,featured_image,slug"
        )
        try:
            data = self.get_json(url)
        except LNException:
            logger.warning("Could not fetch novel page for %s", slug)
            return None
        if not isinstance(data, dict) or not data.get("content"):
            return None
        return data

    def _apply_page_metadata(self) -> None:
        page = self._fetch_novel_page()
        if not page:
            return
        content = page.get("content") or ""
        soup = self.make_soup(content)
        lines = [
            line.strip() for line in soup.get_text("\n", strip=True).split("\n") if line.strip()
        ]

        cover = self._extract_cover(soup)
        if cover:
            self.novel_cover = cover

        status = self._extract_status(lines)
        if status is not None:
            self.status = status

        synopsis = self._extract_synopsis(lines)
        if synopsis:
            self.novel_synopsis = synopsis

        self._apply_notes_metadata(lines)

    def _extract_cover(self, soup: Any) -> str | None:
        for img in soup.find_all("img"):
            src = str(
                img.get("data-orig-file")
                or img.get("data-large-file")
                or img.get("data-src")
                or img.get("src")
                or ""
            ).strip()
            if not src or src.startswith("data:"):
                continue
            if re.search(
                r"gravatar|wp\.com/latex|pixel\.wp\.com|emoji|s\.w\.org|"
                r"wpcom-smileys|googleusercontent|stats\.wp\.com|"
                r"[\?&]w=\d{1,2}(?:&|$)|_w=\d{1,2}px",
                src,
                re.IGNORECASE,
            ):
                continue
            width = str(img.get("width") or "")
            height = str(img.get("height") or "")
            if width.isdigit() and int(width) <= 60:
                continue
            if height.isdigit() and int(height) <= 60:
                continue
            return _photon(src)
        return None

    def _extract_status(self, lines: list[str]) -> NovelStatus | None:
        for i, line in enumerate(lines):
            if re.match(r"^status\s*:?\s*$", line, re.IGNORECASE) and i + 1 < len(lines):
                status = _parse_status(lines[i + 1])
                if status is not None:
                    return status
            m = _STATUS_LINE_RE.match(line)
            if m:
                status = _parse_status(m.group(1))
                if status is not None:
                    return status
        return None

    def _extract_synopsis(self, lines: list[str]) -> str:
        syn: list[str] = []
        in_syn = False
        for line in lines:
            if re.match(r"^summary\s*:?\s*$", line, re.IGNORECASE):
                in_syn = True
                continue
            if in_syn and re.match(
                r"^(?:translator.?s?\s+notes?|list of chapters|table of contents)\s*:?\s*$",
                line,
                re.IGNORECASE,
            ):
                break
            if in_syn and _SYN_SKIP_RE.match(line):
                continue
            if in_syn:
                # skip standalone status/subscription values that leaked
                if re.match(r"^(?:free|paid|completed|ongoing|hiatus)\s*$", line, re.IGNORECASE):
                    continue
                syn.append(line)
        return "\n".join(syn).strip()

    def _apply_notes_metadata(self, lines: list[str]) -> None:
        start = None
        for i, line in enumerate(lines):
            if re.match(r"^translator.?s?\s+notes?\s*:?\s*$", line, re.IGNORECASE):
                start = i
                break
        if start is None:
            return
        notes_lines: list[str] = []
        for line in lines[start + 1 :]:
            if re.match(
                r"^(?:list of chapters|table of contents|contribute!?)\s*:?\s*$",
                line,
                re.IGNORECASE,
            ):
                break
            notes_lines.append(line)
        notes_text = "\n".join(notes_lines)

        author = self._extract_author(notes_text)
        if author:
            self.novel_author = author

        for alt in self._extract_alt_titles(notes_text):
            if (
                alt
                and alt.lower() != (self.novel_title or "").lower()
                and alt not in self.alternative_titles
            ):
                self.alternative_titles.append(alt)

    def _extract_author(self, notes_text: str) -> str | None:
        m = re.search(
            r"[Ww]ritten\s+by\s+([A-Z][A-Za-z .'\-]{1,60}?)(?=\s+and\b|\s+originally\b|\s+was\b|\s*\(|\s*\n|$)",
            notes_text,
        )
        if m:
            name = " ".join(m.group(1).split()).strip(" .'-")
            if name and not re.search(r"\b(?:the|this|that|which|is|by)\b", name, re.IGNORECASE):
                return name
        m = re.search(r"\b(?:by|in)\s+([A-Z][A-Za-z ]{2,40}?)(?:'s|’s)\s+", notes_text)
        if m:
            name = " ".join(m.group(1).split()).strip()
            if name:
                return name
        return None

    def _extract_alt_titles(self, notes_text: str) -> list[str]:
        alts: list[str] = []
        # Original title in parens, e.g. "(恒星时刻, Stellar Moment, Sidereal Hour)".
        for m in _CJK_PAREN_RE.finditer(notes_text):
            val = " ".join(m.group(1).split()).strip()
            after = notes_text[m.end() : m.end() + 40].lower()
            # Skip author's Chinese name, e.g. "(稚楚) and originally published".
            if re.match(r"\s*and\s+(?:originally|was\b|is\b)", after):
                continue
            # Split comma-separated alternative names (these are distinct titles).
            parts = [p.strip() for p in re.split(r"\s*[,/]\s*", val) if p.strip()]
            for part in parts:
                if len(part) < 2:
                    continue
                if part not in alts:
                    alts.append(part)
        # "also called \"Everywhere in Jianghu are tyrants\""
        m2 = re.search(
            r"""also\s+called\s+["“]([^"”]+)["”]""",
            notes_text,
            re.IGNORECASE,
        )
        if m2:
            name = " ".join(m2.group(1).split()).strip()
            # Strip a trailing CJK-original paren already captured above.
            name = re.sub(r"\s*[\(（][^\)）]*[\u4e00-\u9fff][^\)）]*[\)）]\s*$", "", name).strip()
            if name and name not in alts:
                alts.append(name)
        return alts
