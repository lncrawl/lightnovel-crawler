"""rumanshi.com (Rumanshi's Lair) — English blog of human translations and original work.

Route: WordPress.com public API (``WordPressComBlogTemplate``). Each novel is a
post category and its chapters are the posts of that category, oldest first.
Posts are multi-categorized under aggregate buckets ("Web Novels", "Works",
"Translated Works", "Original Works", "Updates", ...) plus genre/meta buckets;
``non_novel_re`` lists those buckets (site-level words, no novel named), so the
remaining title-like categories are the novels, listed at their category URLs.
Only title-like categories with at least one chapter post are listed, so a
future aggregate bucket with posts alone does not become a fake novel.

Most posts are announcement stubs: a few lines plus a link to the real chapter
page on the same site. ``download_chapter_body`` follows that link when the post
body is short, or when a longer announcement (under 500 words) announces the
link, and takes the page's ``div.entry-content``; full-text posts are used
as-is. Announcement/recruitment/drop posts carry no chapter marker and no
chapter link, so they are not chapters. Some stubs link only off-site (e.g.
Harem V2C12-14 to fantasy-books.live): those keep the announcement as the
recorded body -- the real text was later reposted on-site under the "V2C12 to
V2C14, Reposted" entry -- and off-site pages are not fetched.

Chapters are grouped into volumes from the title's volume marker ("Volume 2,
Chapter 1", ``V2C6``): a chapter without a marker keeps the previous chapter's
volume. Duplicate announcements of the same chapter page (the v2 reposts)
keep only the later post.

MTL: the site's own label is the ``mtl`` category (tag ``mtl`` too), applied
per post. A novel counts as MTL-labelled when at least half of its chapter
posts carry that label: Din No Monshou 1/1 and Divine Dragon Girl and Failure
Dragon Knight 1/2 (Chapter 26; Chapter 27 is an unlabelled stub) are, so they
stay out of search and set ``has_mtl`` when read by URL. Isekai Cheat is
not: 0/13 of its chapter posts are labelled (the 14th in-category post,
"Dropping Isekai Cheat", is an announcement, not a chapter) — its two
MTL-labelled prologue posts sit only in aggregate categories, never under
``isekai-cheat`` — and the few MTL-marked posts inside otherwise clean novels
(e.g. Other Worlds Monster Breeder Chapter 1, "Translator (mtl, mostly)" on
its page) do not make the novel MTL. The site gives no cover
(``featured_image`` is empty), author, synopsis or status, so those stay unset.
"""

from __future__ import annotations

from collections import Counter
from html import unescape
import logging
import re
from typing import Any
from urllib.parse import unquote, urlparse

from lncrawl.core.models import Chapter, Novel, Volume
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

logger = logging.getLogger(__name__)

# Aggregate / genre / meta categories that are not novels (25 of the 35; the
# other 10 title-like categories are the novels). "mtl" is in here too: it is a
# label bucket, handled separately below, never a novel itself.
# "minimization-mission" is in here too: its sole post is a personal-finance
# diary entry, not a novel chapter, so it is excluded as a non-novel bucket
# even though it has a chapter-shaped title.
_NON_NOVEL_RE = re.compile(
    r"^(?:anime|announcements|artworks|health-and-fitness|japanese|journey|life"
    r"|minimization-mission|mtl|music|original-works|other|poetry|random"
    r"|recruitment|rumans-shelf|school|short-series|short-story|sundays-stuff"
    r"|translated-works|uncategorized|updates|web-novels|works)$"
)
_MTL_SLUG = "mtl"
# A novel whose chapter posts are at least half MTL-labelled is an MTL novel.
_MTL_SHARE = 0.5
# Chapter markers in a post title: "Chapter 12", "Chapter 1 (Teaser)",
# "Prologue", "V1C2" / "V1SS1", "Volume 2, Goddess (1)", "… – 1", "Week 1; Day 1".
_CHAPTER_RE = re.compile(
    r"\bChapter\s*(?:\d|\()|\b(?:Prologue|Epilogue|Interlude)\b"
    r"|\bV\d+\s*(?:C|SS)\d+\b|\bVolume\s+\d+\b[^.]*\(\d+\)"
    r"|\bWeek\s+\d+\b|[–—-]\s*\d+\s*$",
    re.IGNORECASE,
)
_TITLE_PREFIX_RE = re.compile(
    r"^.{1,80}?\s*[–—-]\s*"
    r"(?=(?:Chapter|Prologue|Epilogue|Interlude|Volume|V\d+\w*))",
    re.IGNORECASE,
)
# A post shorter than this that links to a chapter page is a stub announcement.
_STUB_MAX_WORDS = 250
# A longer announcement stub (patron thanks, schedule, ...) can still be a stub
# when it announces its chapter link: follow it under this many words.
_STUB_ANNOUNCE_MAX_WORDS = 500
_LINK_ANNOUNCE_RE = re.compile(
    r"\bhere(?:['’]s| is)\b[^.]{0,40}\blink\b|\blink\s+is\b"
    r"|\b(?:adf\.ly|tmearn|ad(?:[- ]free)?|direct|chapter)\s+link\b"
    r"|\bhave the link\b",
    re.IGNORECASE,
)
# "Volume 2, Chapter 1" / "Volume 2, Goddess (1)" at a title's start, and the
# compact "V2C6" / "V1SS1" / "V2G3" markers anywhere in a title.
_VOLUME_LONG_RE = re.compile(r"^Volume\s+(\d+)\s*,?\s*", re.IGNORECASE)
_VOLUME_COMPACT_RE = re.compile(r"\bV(\d+)(C|SS|G)(\d+)\b", re.IGNORECASE)
_CHAPTER_LINK_RE = re.compile(
    r"chapter|prologue|epilogue|interlude|-v\d+c\d+|v\d+ss\d+", re.IGNORECASE
)
_NON_CHAPTER_SEGMENTS = {
    "schedule",
    "about",
    "contact",
    "links",
    "home",
    "category",
    "tag",
}
_HOSTS = {"rumanshi.com", "rumanshi.wordpress.com"}
# Tags that describe the post/site, not the novel (language / format labels).
_TAG_STOPLIST = {
    "announcement",
    "english",
    "light-novel",
    "mtl",
    "novel",
    "original",
    "teaser",
    "tl",
    "translation",
    "update",
    "web-novel",
}
_CREDIT_RE = re.compile(
    r"^(?:Translator|Editor|Comments?|Translation|TL|TLC|ED|Help|NovelUpdates)\b"
    r"(?:\s*\([^)]*\))?(?:\s+[A-Za-z][\w-]*){0,2}\s*:",
    re.IGNORECASE,
)
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_SHARE_RE = re.compile(r"^share this\b|^like loading\b", re.IGNORECASE)
_HREF_RE = re.compile(r"""href\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")


def _clean_text(text: str) -> str:
    return " ".join(unescape(text or "").replace("\xa0", " ").split())


def _word_count(html: str) -> int:
    return len(_TAG_STRIP_RE.sub(" ", html or "").split())


def _plain_text(html: str) -> str:
    return _clean_text(_TAG_STRIP_RE.sub(" ", html or ""))


def _cat_slugs(post: dict[str, Any]) -> set[str]:
    return {
        str(t.get("slug") or "") for t in (post.get("categories") or {}).values() if t.get("slug")
    }


def _is_mtl_post(post: dict[str, Any]) -> bool:
    tags = {str(t.get("slug") or "") for t in (post.get("tags") or {}).values() if t.get("slug")}
    return _MTL_SLUG in _cat_slugs(post) or _MTL_SLUG in tags


def _chapter_link(html: str) -> str | None:
    """Same-site chapter page a stub post links to, or None.

    Prefers a link whose last segment looks like a chapter; otherwise the first
    same-site link that is not a menu/archive page. One doubled URL in the data
    (``.../chapter-41/https://...``) is cut at the second scheme.
    """
    fallback: str | None = None
    for href in _HREF_RE.findall(html or ""):
        href = href.strip()
        second = href.find("http", 8)
        if second > 0:
            href = href[:second].strip()
        parsed = urlparse(href)
        host = (parsed.hostname or "").lower()
        if host not in _HOSTS and not host.endswith(".rumanshi.com"):
            continue
        segs = [s for s in parsed.path.split("/") if s]
        if not segs or segs[-1].lower() in _NON_CHAPTER_SEGMENTS:
            continue
        if any(s.lower() in ("category", "tag") for s in segs):
            continue
        url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        if _CHAPTER_LINK_RE.search(segs[-1]):
            return url
        if fallback is None:
            fallback = url
    return fallback


def _is_stub(content: str) -> bool:
    """A stub announcement: a same-site chapter link, short or announcing it."""
    words = _word_count(content)
    if words >= _STUB_ANNOUNCE_MAX_WORDS or not _chapter_link(content):
        return False
    return words < _STUB_MAX_WORDS or bool(_LINK_ANNOUNCE_RE.search(_plain_text(content)))


def _is_chapter_post(post: dict[str, Any]) -> bool:
    """A chapter post: a chapter marker in the title, or a stub linking one."""
    if _CHAPTER_RE.search(_clean_text(post.get("title") or "")):
        return True
    return _is_stub(post.get("content") or "")


def _volume_of(title: str, current: int) -> tuple[str, int]:
    """(title without its volume marker, volume); unmarked titles keep `current`.

    "Volume 2, Chapter 1" loses "Volume 2,"; a compact marker is unpacked
    (``V2C6`` -> "Chapter 6", ``V1SS1`` -> "Side Story 1"; ``V2G3`` keeps its
    "G3" -- the unnamed Goddess interlude marker loses only the volume).
    """
    m = _VOLUME_LONG_RE.match(title)
    if m:
        return title[m.end() :].strip() or title, int(m.group(1))
    m = _VOLUME_COMPACT_RE.search(title)
    if not m:
        return title, current

    def repl(cm: re.Match[str]) -> str:
        kind, num = cm.group(2).upper(), cm.group(3)
        if kind == "C":
            return f"Chapter {num}"
        if kind == "SS":
            return f"Side Story {num}"
        return f"G{num}"

    return _VOLUME_COMPACT_RE.sub(repl, title), int(m.group(1))


def _mtl_slugs(posts: list[dict[str, Any]]) -> set[str]:
    """Title-like category slugs whose chapter posts are at least half MTL-labelled."""
    total: Counter[str] = Counter()
    mtl: Counter[str] = Counter()
    for post in posts:
        if not _is_chapter_post(post):
            continue
        for slug in _cat_slugs(post):
            if _NON_NOVEL_RE.match(slug):
                continue
            total[slug] += 1
            if _is_mtl_post(post):
                mtl[slug] += 1
    return {slug for slug, n in total.items() if n and mtl[slug] / n >= _MTL_SHARE}


def _kind_of(title: str) -> str | None:
    """Chapter kind the site itself marks in the title, or None for main chapters."""
    t = title or ""
    if re.search(r"\bPrologue\b", t, re.IGNORECASE):
        return "prologue"
    if re.search(r"\bEpilogue\b", t, re.IGNORECASE):
        return "epilogue"
    if re.search(r"\bIllustration", t, re.IGNORECASE):
        return "illustration"
    if re.search(r"\bInterlude\b|\bV\d+\s*SS\d+\b|side\s+stor", t, re.IGNORECASE):
        return "side"
    return None


class RumanshiCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://rumanshi.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL_RE

    _all: list[dict[str, Any]] | None

    def initialize(self) -> None:
        self._all = None

    # -- catalog -------------------------------------------------------- #

    def _menu_pages(self) -> dict[str, str]:
        """No menu pages are used: novels are listed at their category URLs."""
        return {}

    def _page_for(self, cat: dict[str, Any], pages: dict[str, str]) -> str:
        return f"{self.home_url}category/{cat['slug']}/"

    def _categories(self) -> list[dict[str, Any]]:
        """Title-like categories with a chapter post, minus the MTL novels."""
        posts = self._all_posts()
        mtl = _mtl_slugs(posts)
        with_chapters = {
            slug for post in posts if _is_chapter_post(post) for slug in _cat_slugs(post)
        }
        return [
            c
            for c in super()._categories()
            if c.get("slug") not in mtl and c.get("slug") in with_chapters
        ]

    def _all_posts(self) -> list[dict[str, Any]]:
        if self._all is None:
            saved = self.novel_url
            self.novel_url = self.home_url
            try:
                self._all = self._posts()
            finally:
                self.novel_url = saved
        return self._all

    # -- classification --------------------------------------------------- #

    def novel_key(self, post: dict[str, Any]) -> str | None:
        terms = [
            t
            for t in (post.get("categories") or {}).values()
            if not self.non_novel_re.match(t.get("slug") or "")
        ]
        if not terms or not _is_chapter_post(post):
            return None
        return _clean_text(str(terms[0].get("name") or "")) or None

    # -- novel ------------------------------------------------------------ #

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        # Reposted (v2) announcements link the same chapter page as the
        # original post: keep only the later post for each target page.
        seen_links: dict[str, Chapter] = {}
        dropped: set[str] = set()
        for ch in self.chapters:
            link = _chapter_link(self._bodies.get(ch.url, ""))
            if not link:
                continue
            if link in seen_links:
                dropped.add(seen_links[link].url)
            seen_links[link] = ch
        if dropped:
            self.chapters = [ch for ch in self.chapters if ch.url not in dropped]
            for url in dropped:
                self._bodies.pop(url, None)
            for i, ch in enumerate(self.chapters, 1):
                ch.id = i
        slug = unquote(self.novel_url.rstrip("/").rsplit("/", 1)[-1])
        if slug in _mtl_slugs(self._all_posts()):
            novel.has_mtl = True
            logger.info(
                "'%s' is MTL-labelled on the site (>= half its posts); has_mtl set",
                self.novel_title,
            )
        # Volume from the title's marker; a title without one keeps the
        # previous chapter's volume (kirikotranslations precedent).
        vol = 1
        for ch in self.chapters:
            ch.title = _TITLE_PREFIX_RE.sub("", _clean_text(ch.title), count=1).strip()
            ch.title, vol = _volume_of(ch.title, vol)
            ch.volume = vol
            kind = _kind_of(ch.title)
            if kind:
                ch["kind"] = kind
        self.volumes = [
            Volume(id=i)
            for i in sorted({ch.volume for ch in self.chapters if ch.volume is not None})
        ]
        self._parse_tags(slug)

    def _parse_tags(self, slug: str) -> None:
        """Novel tags: the post tags recurring across this novel's chapter posts."""
        posts = [p for p in self._all_posts() if slug in _cat_slugs(p) and _is_chapter_post(p)]
        if not posts:
            return
        counts: Counter[str] = Counter()
        names: dict[str, str] = {}
        for p in posts:
            seen: set[str] = set()
            for t in (p.get("tags") or {}).values():
                tslug = str(t.get("slug") or "")
                name = _clean_text(str(t.get("name") or ""))
                if not tslug or not name or tslug in _TAG_STOPLIST or tslug in seen:
                    continue
                seen.add(tslug)
                counts[tslug] += 1
                names.setdefault(tslug, name)
        min_count = 2 if len(posts) >= 10 else 1
        ranked = sorted(
            (s for s, n in counts.items() if n >= min_count),
            key=lambda s: (-counts[s], names[s].lower()),
        )
        self.novel_tags = [names[s] for s in ranked[:12]]

    # -- chapter body ----------------------------------------------------- #

    def _strip_leading_credits(self, el: Any) -> None:
        """Drop leading credit lines (split on <br>) from an element.

        Only the leading segments go: a paragraph that glues credits to the
        story opening keeps the story. An element whose segments are all
        credits is removed whole.
        """
        segments = _BR_RE.split(el.decode_contents())
        texts = [_clean_text(_TAG_STRIP_RE.sub(" ", seg)) for seg in segments]
        cut = 0
        while cut < len(texts) and (not texts[cut] or _CREDIT_RE.match(texts[cut])):
            cut += 1
        if cut == 0:
            return
        if cut >= len(texts):
            el.decompose()
            return
        frag = self.make_soup("<br/>".join(segments[cut:]))
        root = frag.body or frag
        el.clear()
        if el.tag is None or root.tag is None:
            return
        for child in list(root.tag.contents):
            el.tag.append(child.extract())

    def _strip_boiler(self, root: Any) -> None:
        paras = list(root.find_all(["p", "li", "h1", "h2", "h3", "h4"]))
        for i, el in enumerate(paras):
            if not el.parent:
                continue
            text = _clean_text(el.get_text(" ", strip=True))
            if not text or len(text) > 400:
                continue
            low = text.lower()
            if _SHARE_RE.match(text) or (
                "previous chapter" in low
                and "next chapter" in low
                and len(text) < 120
                and re.fullmatch(r"[\[\]\s|←→«»a-z]*", low)
            ):
                el.decompose()
            elif i < 3:
                self._strip_leading_credits(el)

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html: str = getattr(self, "_bodies", {}).pop(chapter.url, "")
        if html:
            if _is_stub(html):
                link = _chapter_link(html)
                if link:
                    try:
                        page = self.get_soup(link)
                    except Exception as e:  # noqa: BLE001 -- fall back to the stub body we already have
                        logger.info("Chapter page %s unreadable (%s); using post body", link, e)
                    else:
                        tag = page.select_one("div.entry-content") or page.select_one("article")
                        if tag:
                            self._strip_boiler(tag)
                            return str(self.cleaner.extract_contents(tag))
            soup = self.make_soup(html)
            if not soup.body:
                return html
            self._strip_boiler(soup.body)
            return str(self.cleaner.extract_contents(soup.body))
        return super()._download_chapter_body(chapter)
