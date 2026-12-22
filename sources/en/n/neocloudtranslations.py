"""Neo Cloud Translations (neocloudtranslations.wordpress.com) — English fan
translations of Chinese novels. Novels are WordPress.com pages with chapter
links; chapter bodies come from the public WordPress.com posts API. TOC pages
may list earlier chapters hosted off-site (e.g. Novel Updates) — those are not
followed. Password-protected posts are skipped (LNException on direct read).
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import quote, unquote, urlparse

from bs4 import Tag

from lncrawl.core.models import Chapter, Novel, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

logger = logging.getLogger(__name__)

_SITE = "neocloudtranslations.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _SITE
# A TOC page is a novel when it links to at least this many on-site chapter posts.
_MIN_CHAPTER_LINKS = 5

# Author line on a novel page: "Author(s): Name (中文)"
_AUTHOR_RE = re.compile(r"^Author\s*\(s\)\s*:\s*(.+)$", re.IGNORECASE)
# Strip a redundant parenthesized CJK alternate when a primary name exists.
_PAREN_CJK_RE = re.compile(r"\s*\(([^)]*[\u3400-\u9fff\uf900-\ufaff][^)]*)\)\s*")
# Lines that are metadata, not synopsis (label-only lines).
_META_LINE_RE = re.compile(
    r"^(?:summary(?:\s+from\b.*)?|support\s+the\s+author\b.*|"
    r"novel\s+updates\s+page\s*:.*|upcoming\s+drama\s+adaptation\s*:.*|"
    r"raws?\s*:.*|translator\s*:.*|status\s*:.*|illustrator\s*:.*|"
    r"title\s*:.*|alternative\s+names?\s*:.*|genre\s*:.*)\s*$",
    re.IGNORECASE,
)
# A line that starts the synopsis block.
_SUMMARY_RE = re.compile(r"^summary(?:\s+from\b.*)?\s*:?\s*$", re.IGNORECASE)
# Support/promo plea in a chapter body (short trailing paragraph).
_SUPPORT_RE = re.compile(
    r"consider\s+supporting|ko-?fi\.com|patreon\.com|buy\s+me\s+a\s+coffee",
    re.IGNORECASE,
)
# Nav-only link text inside chapter bodies.
_NAV_TEXT_RE = re.compile(
    r"^(?:prev(?:ious)?(?:\s+chapter)?|next(?:\s+chapter)?|toc|"
    r"table\s+of\s+contents?|home|index)\s*$",
    re.IGNORECASE,
)
# On-site chapter/post link on a TOC page.
_POST_LINK_RE = re.compile(
    r"^https?://neocloudtranslations\.wordpress\.com/\d{4}/\d{2}/\d{2}/.+",
    re.IGNORECASE,
)


def _norm_url(url: str) -> str:
    url = (url or "").split("?")[0].split("#")[0]
    if url and not url.endswith("/"):
        url += "/"
    return unquote(url).lower()


def _slug_from_url(url: str) -> str | None:
    segs = [s for s in urlparse(url).path.split("/") if s]
    if not segs:
        return None
    if len(segs) >= 2 and segs[-2] == "category":
        return unquote(segs[-1]).lower()
    return unquote(segs[-1]).lower()


class NeocloudtranslationsCrawler(WordPressComBlogTemplate):
    base_url = ["https://neocloudtranslations.wordpress.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self._page_cache: dict[str, dict[str, Any]] | None = None

    # -- catalog ------------------------------------------------------- #

    def _pages(self) -> list[dict[str, Any]]:
        cached = getattr(self, "_page_cache", None)
        if cached is not None:
            return list(cached.values())
        data = self.get_json(f"{_API}/posts/?type=page&number=100&fields=ID,title,URL,slug,content")
        pages = [p for p in (data.get("posts") or []) if isinstance(p, dict) and p.get("slug")]
        self._page_cache = {str(p["slug"]).lower(): p for p in pages}
        return pages

    def _is_novel_page(self, page: dict[str, Any]) -> bool:
        content = page.get("content") or ""
        links = re.findall(r'href="([^"]+)"', content)
        onsite = 0
        for href in links:
            if _POST_LINK_RE.match(href.strip()):
                onsite += 1
                if onsite >= _MIN_CHAPTER_LINKS:
                    return True
        return False

    def _build_catalog(self) -> list[dict[str, Any]]:
        pages = [p for p in self._pages() if self._is_novel_page(p)]
        if len(pages) < 3:
            raise LNException(
                f"Neo Cloud Translations catalog too small or unavailable ({len(pages)} novel pages)"
            )
        return [
            {
                "title": unescape(p.get("title") or "").strip(),
                "url": f"{self.home_url}{p['slug']}/",
                "slug": str(p["slug"]).lower(),
            }
            for p in pages
        ]

    def _catalog(self) -> list[dict[str, Any]]:
        return self._build_catalog()

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        rows = self._catalog()
        return [
            SearchResult(title=r["title"], url=r["url"])
            for r in rows
            if all(t in r["title"].lower() for t in terms)
        ][:50]

    # -- novel identification ------------------------------------------ #

    def _novel_slug(self) -> str | None:
        return _slug_from_url(self.novel_url)

    def _novel_term(self) -> str | None:
        # Always fetch all posts: a category filter would miss Strongest God
        # (no category) and would include miscategorized posts in Chasing Tides.
        return None

    def novel_key(self, post: dict[str, Any]) -> str | None:
        # The template does not request the "slug" field, so derive it from the URL.
        url = str(post.get("URL") or post.get("url") or "")
        slug = urlparse(url).path.rstrip("/").split("/")[-1].lower()
        if not slug:
            slug = str(post.get("slug") or "").lower()
        page_slug = self._novel_slug()
        if page_slug and slug.startswith(page_slug + "-"):
            return page_slug
        return None

    # -- page metadata ------------------------------------------------- #

    def _fetch_page(self) -> dict[str, Any] | None:
        slug = self._novel_slug()
        if not slug:
            return None
        # Use cached pages when available.
        cache: dict[str, dict[str, Any]] | None = getattr(self, "_page_cache", None)
        if cache and slug in cache:
            return cache[slug]
        try:
            data = self.get_json(
                f"{_API}/posts/slug:{quote(slug, safe='')}?type=page&fields=ID,title,URL,slug,content"
            )
        except Exception:
            logger.debug("Could not fetch page for slug %s", slug, exc_info=True)
            return None
        if not isinstance(data, dict) or not data.get("slug"):
            return None
        if cache is None:
            cache = {}
            self._page_cache = cache
        cache[str(data["slug"]).lower()] = data
        return data

    @staticmethod
    def _parse_authors(text: str) -> str:
        raw = _AUTHOR_RE.match(text)
        if not raw:
            return ""
        value = raw.group(1).strip()
        # "Name (中文) / Other" -> keep primary names, drop CJK alternates in parens.
        parts = [p.strip() for p in re.split(r"\s*/\s*", value) if p.strip()]
        cleaned: list[str] = []
        for part in parts:
            # Strip parenthesized CJK alternates when a primary name remains.
            no_cjk = _PAREN_CJK_RE.sub(" ", part).strip()
            no_cjk = re.sub(r"\s+", " ", no_cjk).strip()
            if no_cjk and not re.fullmatch(r"[\u3400-\u9fff\uf900-\ufaff\s·・]+", no_cjk):
                cleaned.append(no_cjk)
                continue
            # The part is itself a CJK-only name (no Latin primary).
            if re.search(r"[\u3400-\u9fff\uf900-\ufaff]", part):
                if not cleaned:
                    cleaned.append(part.strip())
                # else drop redundant CJK alternate
                continue
            if no_cjk:
                cleaned.append(no_cjk)
        # Deduplicate while preserving order.
        seen: set[str] = set()
        out: list[str] = []
        for name in cleaned:
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(name)
        return ", ".join(out)

    def _apply_page_meta(self, page: dict[str, Any] | None) -> None:
        if not page:
            return
        title = unescape(page.get("title") or "").strip()
        if title:
            self.novel_title = title

        content = page.get("content") or ""
        soup = self.make_soup(content)
        # Collect block-level text in order.
        blocks: list[tuple[str, str]] = []  # (tag, text)
        for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
            # Skip elements inside the TOC list.
            parent_ul = el.closest("ul")
            if parent_ul:
                classes: list[str] | str = parent_ul.get("class") or []
                if any("wp-block-list" in str(c) for c in classes):
                    continue
            parts: list[str] = []
            for node in cast(Tag, el.tag).descendants:
                if getattr(node, "name", None) == "br":
                    parts.append("\n")
                elif isinstance(node, str):
                    parts.append(str(node))
            text = "".join(parts)
            text = re.sub(r"[ \t]+", " ", text)
            text = re.sub(r" ?\n ?", "\n", text)
            text = re.sub(r"\n{3,}", "\n\n", text).strip()
            if text:
                blocks.append((el.name, text))

        alt_candidates: list[str] = []
        authors = ""
        synopsis_parts: list[str] = []
        in_summary = False
        saw_author = False

        for _tag, text in blocks:
            # Split on internal newlines for line-level metadata.
            lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
            if not lines:
                continue

            # Author line.
            author_found = False
            remaining: list[str] = []
            for ln in lines:
                m = _AUTHOR_RE.match(ln)
                if m and not authors:
                    authors = self._parse_authors(ln)
                    saw_author = True
                    author_found = True
                    continue
                if _SUMMARY_RE.match(ln):
                    in_summary = True
                    continue
                if _META_LINE_RE.match(ln):
                    # metadata label line; skip
                    if "summary" in ln.lower():
                        in_summary = True
                    continue
                remaining.append(ln)

            if not remaining:
                continue

            # The first short CJK line before author/summary is an alt title.
            if not saw_author and not in_summary and not author_found:
                for ln in remaining:
                    if (
                        len(ln) <= 120
                        and re.search(r"[\u3400-\u9fff\uf900-\ufaff]", ln)
                        and not re.search(r"[.!?]{2,}", ln)
                    ):
                        alt_candidates.append(ln)
                    else:
                        # Not a title line; could be synopsis if summary already implied
                        break
                # If we only collected alt candidates, continue.
                if alt_candidates and all(ln in alt_candidates for ln in remaining):
                    continue
                # Drop alt candidates from remaining for further processing.
                remaining = [ln for ln in remaining if ln not in alt_candidates]

            if not remaining:
                continue

            # Synopsis collection.
            if in_summary:
                for ln in remaining:
                    if _META_LINE_RE.match(ln):
                        continue
                    # Stop at TOC-ish hints that leaked outside ul.
                    if (
                        re.match(
                            r"^(?:chapters?\s+\d|prologue\b|volume\s+\d)\b",
                            ln,
                            re.IGNORECASE,
                        )
                        and len(ln) < 120
                    ):
                        in_summary = False
                        break
                    synopsis_parts.append(ln)
            else:
                # Before summary: ignore stray metadata, but if we already saw
                # author and this is a long paragraph, it might be synopsis
                # (some pages put summary marker oddly).
                # Do not guess; wait for explicit Summary marker.
                pass

        if authors:
            self.novel_author = authors

        if alt_candidates:
            seen: set[str] = set()
            alts: list[str] = []
            for a in alt_candidates:
                k = a.lower()
                if k in seen or k == self.novel_title.lower():
                    continue
                seen.add(k)
                alts.append(a)
            self.alternative_titles = alts

        # Clean synopsis: drop empty/duplicate-ish and stop at obvious meta.
        clean_syn: list[str] = []
        for para in synopsis_parts:
            p = para.strip()
            if not p:
                continue
            if _META_LINE_RE.match(p):
                continue
            clean_syn.append(p)
        if clean_syn:
            self.novel_synopsis = "\n".join(clean_syn)

    # -- novel --------------------------------------------------------- #

    def _clean_chapter_titles(self) -> None:
        title = (self.novel_title or "").strip()
        if not title:
            return
        prefix_re = re.compile(
            r"^\s*" + re.escape(title) + r"\s*[–—\-:]\s*",
            re.IGNORECASE,
        )
        for ch in self.chapters:
            raw = (ch.title or "").strip()
            cleaned = prefix_re.sub("", raw, count=1).strip()
            if cleaned:
                ch.title = cleaned

    def _read_novel(self, novel: Novel) -> None:
        page = self._fetch_page()
        super()._read_novel(novel)
        self._apply_page_meta(page)
        # Ensure the novel URL is canonicalized to the page URL when known.
        if page and page.get("slug"):
            self.novel_url = f"{self.home_url}{page['slug']}/"
        # Fallback: humanize the slug when no page title was available.
        slug = self._novel_slug() or ""
        if slug and (not self.novel_title or self.novel_title == slug):
            self.novel_title = slug.replace("-", " ").strip().title()
        self._clean_chapter_titles()

    # -- chapter body -------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        body = super()._download_chapter_body(chapter)
        root = self.make_soup(body).body if body else None
        if not root:
            return body

        # Remove share widgets / embeds / junk blocks.
        for sel in (
            "div.sharedaddy",
            "div#jp-post-flair",
            ".post-navigation",
            "script",
            "style",
            "noscript",
            "iframe",
            "form",
        ):
            for el in root.select(sel):
                el.decompose()

        # Remove support links/images (ko-fi, patreon, buymeacoffee, etc.).
        for a in list(root.find_all("a", href=True)):
            href = str(a.get("href") or "")
            if _SUPPORT_RE.search(href):
                a.decompose()
        for img in list(root.find_all("img")):
            src = str(img.get("src") or "")
            alt = str(img.get("alt") or "")
            if _SUPPORT_RE.search(src) or _SUPPORT_RE.search(alt):
                img.decompose()

        # Remove nav-only blocks (Prev/ToC/Next). Cleaner may have stripped classes.
        for block in list(root.find_all(["div", "nav", "p"])):
            links = [a.get_text(" ", strip=True) for a in block.find_all("a")]
            texts = [t for t in links if t]
            if texts and all(_NAV_TEXT_RE.match(t) for t in texts):
                # Only drop if there's no other meaningful content.
                rest = " ".join(block.get_text(" ", strip=True).split())
                rest = " ".join(t for t in rest.split() if not _NAV_TEXT_RE.match(t))
                if not rest and not block.find("img"):
                    block.decompose()

        # Remove support-plea paragraphs and nav-only paragraphs.
        for el in list(root.find_all(["p", "div"])):
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            if _NAV_TEXT_RE.match(text) and not el.find("img"):
                el.decompose()
                continue
            if len(text) <= 220 and _SUPPORT_RE.search(text):
                el.decompose()
                continue

        # Remove empty containers left behind.
        for tag in ("p", "div", "span"):
            for el in list(root.find_all(tag)):
                if not el.get_text(strip=True) and not el.find("img"):
                    el.decompose()

        # Drop leading decorative separators.
        for child in list(root.children):
            name = getattr(child, "name", None)
            if name == "hr":
                child.decompose()
                continue
            if name is None and not str(child).strip():
                # whitespace / NavigableString
                continue
            break

        return "".join(str(el) for el in root.contents)
