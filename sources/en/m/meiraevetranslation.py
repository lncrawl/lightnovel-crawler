"""meiraevetranslation.wordpress.com (Meiraeva Translation) — a WordPress.com
blog of fan translations of Japanese web novels, read through the public API
(``WordPressComBlogTemplate``). Each novel is a category; the Announcement and
Project buckets are not novels.

The first post of three novels is a synopsis/intro post (labelled Author /
Synopsis / Raw lines, no chapter heading) carrying the metadata; it is not a
chapter. Character-introduction posts are kept as side chapters. Novels
without an intro post take author and synopsis from their entry in the
Project list post, which also carries status annotations. Post titles are the
novel title on every chapter, so chapter titles are read from the heading at
the head of each body.

One novel declares itself machine-translated in its chapter notes
("please be aware that this is MTL", "heavy MTL user"): chapters carrying
such a declaration flag the novel ``has_mtl`` and keep it out of search and
browse, while it stays readable by direct URL. The declaration is detected
from the chapter bodies themselves, never from a fixed list; a novel whose
notes only announce a teaser campaign carries no such declaration and is
kept normally. A declaration in a non-novel post (the Announcement bucket)
names no novel, so it flags the sole novel category already posting at
that date — the only one with a post dated on or before it — and flags
nothing when several had posted by then; a direct read of a flagged
category sets ``has_mtl`` from the same slug set.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)
from lncrawl.utils.source_tools import html_to_lines

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_FIELDS = "ID,title,URL,slug,date,categories,tags,content"
_NON_NOVEL = re.compile(r"^(?:announcement|project|uncategorized|no-category)$")
# A translator's own declaration that the text is machine translation.
_MTL_DECL_RE = re.compile(
    r"\bthis is MTL\b|\bheavy MTL (?:user|use)\b|\b100%\s*MTL\b", re.IGNORECASE
)
_AUTHOR_LINE_RE = re.compile(r"^\(?Author\s*[:：]\s*(.+)$")
_AUTHOR_JA_RE = re.compile(r"^作者[：:]\s*(.+)$")
_SYNOPSIS_RE = re.compile(r"^Synopsis\s*[:：]\s*(.*)$")
_RAW_RE = re.compile(r"^(?:Raw\s*:|Original Link\b)")
_TL_RE = re.compile(r"^(?:TL Note:|TN:|TL Corner:)")
_TL_NOTE_HEAD_RE = re.compile(
    r"^(?:winner of|here it is|random updates|part of my|edit:|please be aware"
    r"|tl corner:|tl note:|<)",
    re.IGNORECASE,
)
_FINISHED_RE = re.compile(r"\b(?:finished|completed) this (?:WN|web novel|novel)\b")
_NAV_WORDS = {
    "previous",
    "next",
    "prev",
    "toc",
    "table",
    "of",
    "contents",
    "chapter",
    "home",
    "index",
    "main",
    "list",
    "project",
    "page",
}
_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file."""
    clean = url.split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _flat(html: str) -> str:
    return " ".join(html_to_lines(html, block_tags=r"p|h\d|li|div|figure|figcaption"))


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", unescape(text or "").lower()))


def _is_nav_only(text: str) -> bool:
    if len(text) > 160:
        return False
    toks = re.findall(r"[a-z]+", text.lower())
    return bool(toks) and all(t in _NAV_WORDS for t in toks)


def _strip_gloss(value: str) -> str:
    value = re.sub(r"\s*\[[^\]]*\]\s*$", "", value).strip()
    value = re.sub(r"\s*¹\s*$", "", value).strip()
    return value.strip("() ").strip()


def _chapter_head(html: str) -> tuple[str | None, str | None]:
    """Chapter title (and kind) from the heading lines at the head of the body."""
    lines = html_to_lines(html, block_tags=r"p|h\d|li|div|figure|figcaption")[:8]
    for i, line in enumerate(lines):
        if i <= 3 and "character introduction" in line.lower():
            return "Character Introduction", "side"
        if len(line) <= 100 and re.match(r"^\d{1,3}[\.\)]\s+\S", line):
            return line, None
        if re.match(r"^\d{1,3}$", line) and i + 1 < len(lines) and len(lines[i + 1]) <= 90:
            return f"{line} {lines[i + 1]}", None
        if i <= 5 and len(line) <= 100 and re.match(r"^\d{1,3}\s+(?=[A-Z0-9])\S", line):
            return line, None
        m = re.match(r"^(Prologue|Epilogue|Afterword)\b", line, re.IGNORECASE)
        if m:
            word = m.group(1).lower()
            return line, "prologue" if word == "prologue" else "epilogue"
    for line in lines[:4]:
        if len(line) <= 90 and not _TL_NOTE_HEAD_RE.match(line):
            return line, None
    return None, None


class MeiraevaTranslationCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://meiraevetranslation.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL
    # No menu page is used: novels are listed at their category URLs.
    category_fallback = True

    _intro_by_slug: dict[str, dict[str, Any]]
    _all_posts_cache: list[dict[str, Any]] | None
    _mtl_slugs_cache: set[str] | None

    def initialize(self) -> None:
        super().initialize()
        self._intro_by_slug = {}
        self._all_posts_cache = None
        self._mtl_slugs_cache = None

    # -- posts ------------------------------------------------------------ #

    def _all_posts(self) -> list[dict[str, Any]]:
        """Every post on the blog, oldest first (one page covers this blog)."""
        if self._all_posts_cache is not None:
            return self._all_posts_cache
        host = urlparse(self.home_url).netloc
        posts: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for _ in range(10):
            url = f"{_API}{host}/posts/?number=100&fields={_FIELDS}&order=ASC"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url) or {}
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict)]
            posts += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        self._all_posts_cache = posts
        return posts

    def _menu_pages(self) -> dict[str, str]:
        """No menu pages are used: novels are listed at their category URLs."""
        return {}

    def _mtl_category_slugs(self) -> set[str]:
        """Novel categories declared MTL in a chapter body or announcement.

        A declaration in a chapter post flags its novel directly. A
        declaration in a non-novel post (e.g. Announcement) names no novel:
        it flags the sole novel category already posting at its date, and
        nothing when several (or none) had posted by then.
        """
        if self._mtl_slugs_cache is not None:
            return self._mtl_slugs_cache
        posts = self._all_posts()
        earliest: dict[str, str] = {}
        for post in posts:
            date = str(post.get("date") or "")[:10]
            if len(date) != 10:
                continue
            for term in (post.get("categories") or {}).values():
                if not isinstance(term, dict):
                    continue
                slug = str(term.get("slug") or "")
                if not slug or _NON_NOVEL.match(slug):
                    continue
                if slug not in earliest or date < earliest[slug]:
                    earliest[slug] = date
        out: set[str] = set()
        for post in posts:
            if not _MTL_DECL_RE.search(_flat(post.get("content") or "")):
                continue
            terms = [
                t
                for t in (post.get("categories") or {}).values()
                if isinstance(t, dict) and not _NON_NOVEL.match(t.get("slug") or "")
            ]
            if terms:
                out.add(str(terms[0].get("slug") or ""))
                continue
            date = str(post.get("date") or "")[:10]
            if len(date) != 10:
                continue
            active = {slug for slug, first in earliest.items() if first <= date}
            if len(active) == 1:
                out.add(next(iter(active)))
        self._mtl_slugs_cache = out
        return out

    def _categories(self) -> list[dict[str, Any]]:
        mtl = self._mtl_category_slugs()
        return [c for c in super()._categories() if c.get("slug") not in mtl]

    # -- novel ------------------------------------------------------------ #

    def novel_key(self, post: dict[str, Any]) -> str | None:
        """The novel category name, or None for non-chapter posts.

        The category's intro post (labelled Author/Synopsis/Raw lines and no
        chapter heading) is stashed for metadata and is not a chapter.
        """
        terms = [
            t
            for t in (post.get("categories") or {}).values()
            if isinstance(t, dict) and not self.non_novel_re.match(t.get("slug") or "")
        ]
        if not terms:
            return None
        if self._is_intro(post):
            self._intro_by_slug[str(terms[0].get("slug") or "")] = post
            return None
        return unescape(str(terms[0].get("name") or "")).strip()

    def _is_intro(self, post: dict[str, Any]) -> bool:
        lines = html_to_lines(
            post.get("content") or "", block_tags=r"p|h\d|li|div|figure|figcaption"
        )
        if len(" ".join(lines).split()) > 200:
            return False
        has_author = any(
            _AUTHOR_LINE_RE.match(line) or _AUTHOR_JA_RE.match(line) for line in lines[:6]
        )
        has_synopsis_or_raw = any(_SYNOPSIS_RE.match(line) or _RAW_RE.match(line) for line in lines)
        has_chapter_head = any(
            re.match(r"^\d{1,3}[\.\)]\s+\S", line)
            or re.match(r"^(Prologue|Epilogue|Afterword)\b", line, re.IGNORECASE)
            or "character introduction" in line.lower()
            for line in lines[:4]
        )
        return bool(has_author and has_synopsis_or_raw and not has_chapter_head)

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        bodies: dict[str, str] = getattr(self, "_bodies", {})
        for ch in self.chapters:
            body = bodies.get(ch.url, "")
            if not body:
                continue
            if _MTL_DECL_RE.search(_flat(body)):
                novel.has_mtl = True
            title, kind = _chapter_head(body)
            if title:
                ch.title = title
            if kind:
                ch.update(kind=kind)
        slug = unquote(self.novel_url.rstrip("/").rsplit("/", 1)[-1]).lower()
        if slug in self._mtl_category_slugs():
            novel.has_mtl = True
        intro = self._intro_by_slug.get(slug)
        if intro is not None:
            self._parse_intro(intro)
        else:
            self._parse_project_entry()
        status = self._project_status()
        if status is not None:
            self.status = status
        if self.chapters:
            last_body = bodies.get(self.chapters[-1].url, "")
            if last_body and _FINISHED_RE.search(_flat(last_body)):
                self.status = NovelStatus.completed

    # -- intro metadata ----------------------------------------------------- #

    def _parse_intro(self, post: dict[str, Any]) -> None:
        lines = html_to_lines(
            post.get("content") or "", block_tags=r"p|h\d|li|div|figure|figcaption"
        )
        author = self._intro_author(lines)
        if author:
            self.novel_author = author
        synopsis = self._intro_synopsis(lines)
        if synopsis:
            self.novel_synopsis = synopsis
        soup = self.make_soup(post.get("content") or "")
        img = soup.select_one("img")
        if img:
            url = _photon(self.image_url(img) or "")
            if url and "blank" not in url:
                self.novel_cover = url

    def _intro_author(self, lines: list[str]) -> str:
        for i, line in enumerate(lines[:8]):
            m = _AUTHOR_LINE_RE.match(line)
            ja = _AUTHOR_JA_RE.match(line)
            if m:
                value = m.group(1).strip()
            elif ja:
                value = ja.group(1).strip()
            else:
                continue
            paren = re.search(r"\(([^()]*)\)\s*¹?\s*$", value)
            if paren and re.search(r"[A-Za-z]{2}", paren.group(1)):
                inner = re.sub(r"^Author\s*[:：]\s*", "", paren.group(1))
                return _strip_gloss(inner)
            if re.search(r"[A-Za-z]{2}", value):
                return _strip_gloss(re.sub(r"[⺀-䶿一-鿿豈-﫿]", " ", value))
            for following in lines[i + 1 : i + 3]:
                pm = re.match(r"^\(([^()]*)\)\s*¹?\s*$", following)
                if pm and re.search(r"[A-Za-z]{2}", pm.group(1)):
                    inner = re.sub(r"^Author\s*[:：]\s*", "", pm.group(1))
                    return _strip_gloss(inner)
            return _strip_gloss(value)
        return ""

    def _intro_synopsis(self, lines: list[str]) -> str:
        for i, line in enumerate(lines):
            m = _SYNOPSIS_RE.match(line)
            if not m:
                continue
            out = [m.group(1).strip()] if m.group(1).strip() else []
            for following in lines[i + 1 :]:
                if (
                    _RAW_RE.match(following)
                    or _TL_RE.match(following)
                    or re.match(r"^update\s+\d", following, re.IGNORECASE)
                ):
                    break
                out.append(following)
            return "\n".join(out).strip()
        start: int | None = None
        for i, line in enumerate(lines):
            if _AUTHOR_LINE_RE.match(line) or _AUTHOR_JA_RE.match(line):
                start = i + 1
                break
        if start is None:
            return ""
        # Skip parenthetical romanisations of the author on following lines.
        while start < len(lines) and re.match(r"^\(.*\)\s*¹?\s*$", lines[start]):
            start += 1
        out = []
        for following in lines[start:]:
            if _RAW_RE.match(following) or _TL_RE.match(following):
                break
            out.append(following)
        return "\n".join(out).strip()

    # -- project list metadata ---------------------------------------------- #

    def _project_posts(self) -> list[dict[str, Any]]:
        out = []
        for post in self._all_posts():
            slugs = [
                str(t.get("slug") or "")
                for t in (post.get("categories") or {}).values()
                if isinstance(t, dict)
            ]
            if "project" in slugs:
                out.append(post)
        return out

    def _title_matches(self, heading: str) -> bool:
        want = _norm(self.novel_title).split()
        got = _norm(heading).split()
        if not want or not got:
            return False
        return got == want or (len(want) >= 4 and got[:4] == want[:4])

    def _parse_project_entry(self) -> None:
        want = _norm(self.novel_title)
        if not want:
            return
        for post in self._project_posts():
            lines = html_to_lines(
                post.get("content") or "", block_tags=r"p|h\d|li|div|figure|figcaption"
            )
            for i, line in enumerate(lines):
                m = re.match(r"^\d+\.\s+(.*)$", line)
                if not m or want not in _norm(m.group(1)):
                    continue
                entry: list[str] = []
                for following in lines[i + 1 :]:
                    if re.match(r"^\d+\.\s+\S", following):
                        break
                    entry.append(following)
                for text in entry:
                    am = re.match(r"^Author\s*[:：]\s*([^|]+?)\s*(?:\||$)", text)
                    if am:
                        self.novel_author = am.group(1).strip()
                        break
                synopsis = ""
                for j, text in enumerate(entry):
                    sm = _SYNOPSIS_RE.match(text)
                    if sm:
                        out = [sm.group(1).strip()] if sm.group(1).strip() else []
                        for following in entry[j + 1 :]:
                            if re.match(r"^Contents\b", following):
                                break
                            out.append(following)
                        synopsis = "\n".join(out).strip()
                        break
                if not synopsis:
                    for j, text in enumerate(entry):
                        if re.match(r"^(?: PageSoup|Author)\s*[:：]", text):
                            continue
                        synopsis = text
                        break
                if synopsis:
                    self.novel_synopsis = synopsis
                return

    def _project_status(self) -> NovelStatus | None:
        mapping = {
            "dropped": NovelStatus.cancelled,
            "author hiatus": NovelStatus.hiatus,
            "hiatus": NovelStatus.hiatus,
            "ongoing": NovelStatus.ongoing,
            "completed": NovelStatus.completed,
            "complete": NovelStatus.completed,
        }
        for post in self._project_posts():
            for line in html_to_lines(
                post.get("content") or "", block_tags=r"p|h\d|li|div|figure|figcaption"
            ):
                m = re.match(
                    r"^(.*?)\s*\((Author Hiatus|Dropped|Ongoing|Completed|Complete|Hiatus)\)\s*$",
                    line,
                    re.IGNORECASE,
                )
                if m and self._title_matches(m.group(1)):
                    return mapping.get(m.group(2).lower())
        return None

    # -- chapter ------------------------------------------------------------ #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        for p in list(soup.body.find_all("p")):
            text = " ".join(p.get_text(" ", strip=True).split())
            if text and _is_nav_only(text):
                p.extract()
        return "".join(str(c) for c in soup.body.contents)
