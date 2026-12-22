"""rainytranslations.wordpress.com: WordPress.com blog of an English fan-translation site.

Route: WordPress.com public API (wordpress_com). A chapter post is titled with its
novel name and volume: "<Novel> Vol. N Ch. M Part P", "<Novel> V1 C1", or
"<Novel> Vol. N Prologue". The novel is the post's category, or the title's
name when the post is filed under no novel category. Browse lists the novel
categories that hold at least one such post.

Many chapter posts hold only an "Uploaded <date>  Continue reading here" stub:
the text is on the page the stub links to (the blog's own WordPress page), so
the chapter URL becomes that page. A stub whose page is not among the blog's live
posts and pages is resolved to the live page it redirects to (an old URL keeps the
same trailing slugs under a renamed volume path); if there is no single such page,
the stub is not a chapter and is left out. Liveness comes from the posts and
pages listings (one request per 100 items), never one request per chapter.
Stubs that share one page are kept once.

Not chapters: takedown notices, teasers, downloads, status reports, notices
and the Chapter Update feed. The site is also served from wpcomstaging.com.

A translator who takes a novel down files a notice titled 'takedown' under the Notice
category and the novel's category, and its chapter pages are then gone. Such a novel is
left out of search and read_novel raises for it. A dropped novel (no takedown) stays
listed while its chapter pages still read.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import quote, unquote, urljoin, urlparse, urlunparse

from bs4 import Tag
from slugify import slugify

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

_SITE = "rainytranslations.wordpress.com"
_HOST = "rainytranslations.wordpress.com"
# Categories that are not novels (the Chapter Update feed repeats the novel posts).
_NON_NOVEL = re.compile(r"^(chapter update|notice|misc|uncategorized)$", re.IGNORECASE)
# A chapter title carries its volume: 'Adonis Vol. 11 Ch. 33 Part 15', 'Elquiness V1 C1'.
_VOL = re.compile(r"\b(?:Vol\.?|V)\s*(\d+)\b\s*", re.IGNORECASE)
# Titles that are not chapters: takedown notices and teasers. Matched on the title only,
# because every chapter body repeats the site's standing "take down" warning.
_NOT_CHAPTER = re.compile(r"\b(takedown|taken down|teaser)\b", re.IGNORECASE)
# Vol-titled posts that are downloads, not chapters: 'Adonis Vol. 5 Ebook Update', 'Rain Vol. 1 pdf, epub, mobi'.
_META = re.compile(r"\b(ebooks?|epub|mobi|pdf|downloads?)\b", re.IGNORECASE)
# The stub's link text.
_STUB = re.compile(r"continue reading here", re.IGNORECASE)
# The site's nav line at the end of a chapter page: 'Previous Page | Next Page'.
_NAVLINE = re.compile(r"^(Previous|Next)\s*(Page|Chapter)?\s*(\|.*)?$", re.IGNORECASE)
# Status codes of a chapter page that no longer exists: the chapter is unavailable.
_GONE = {404, 410, 451}
# A takedown notice's title: its chapters are removed. A 'dropped' notice keeps them readable.
_TAKEDOWN = re.compile(r"\b(takedown|taken down)\b", re.IGNORECASE)
# The series page's synopsis heading, and the line that ends the synopsis (the volume list).
_SYNOPSIS_HEAD = re.compile(r"^(story synopsis|synopsis|summary)$", re.IGNORECASE)
_SECTION_END = re.compile(r"^(volume|vol\.|chapter)\s", re.IGNORECASE)
# The series page's author line: 'is a Korean novel series written by Lee Hwan (이환).'
_AUTHOR = re.compile(
    r"\bwritten by\s+([^.()]+?)(?:\s+and illustrated by|\s*\(|\.|$)", re.IGNORECASE
)

_STOP = {"a", "an", "and", "in", "of", "on", "the", "to"}
# Listing pages read per crawler (100 items each).
_MAX_PAGES = 50


def _path(url: str) -> str:
    """Path of a URL without host, query or trailing slash: the key of a live post or page."""
    return urlparse(url).path.rstrip("/")


def _live_match(target: str | None, live: set[str]) -> str | None:
    """The live path a stub's target resolves to: the target itself when live, else the one live path
    ending in the same trailing segments (up to two), which is where an old URL redirects. None if
    there is no such single path."""
    if not target:
        return None
    p = _path(target)
    if p in live:
        return p
    segs = [s for s in p.split("/") if s]
    n = min(2, len(segs))
    if not n:
        return None
    tail = segs[-n:]
    cands = [q for q in live if [s for s in q.split("/") if s][-n:] == tail]
    return cands[0] if len(cands) == 1 else None


def _abbreviates(short: str, full: str) -> bool:
    """True when ``short`` keeps the trailing words of ``full`` and cuts the leading ones to initials:
    'cotr-winterer' for 'children-of-the-rune-winterer' (initials with or without stop words)."""
    s, f = short.split("-"), full.split("-")
    for k in range(1, len(s)):
        tail = s[k:]
        if len(f) - len(tail) < 2 or f[len(f) - len(tail) :] != tail:
            continue
        head = f[: len(f) - len(tail)]
        if "".join(s[:k]) in (
            "".join(w[0] for w in head),
            "".join(w[0] for w in head if w not in _STOP),
        ):
            return True
    return False


logger = logging.getLogger(__name__)


class RainyTranslationsCrawler(WordPressComBlogTemplate):
    base_url = [
        "https://rainytranslations.wordpress.com/",
        "https://rainytranslations.wpcomstaging.com/",
    ]
    language = "en"

    def _categories(self) -> list[dict[str, Any]]:
        url = f"https://public-api.wordpress.com/rest/v1.1/sites/{_SITE}/categories?number=100"
        return cast(list[dict[str, Any]], self.get_json(url).get("categories") or [])

    def _novel_term(self) -> None:
        # Chapter posts filed under no novel category carry the novel name only in the title,
        # so the whole blog is read and each post is matched by novel_key.
        return None

    def novel_key(self, post: dict[str, Any]) -> str | None:
        title = unescape(post.get("title") or "")
        m = _VOL.search(title)
        if not m or _NOT_CHAPTER.search(title) or _META.search(title):
            return None
        for c in (post.get("categories") or {}).values():
            if not _NON_NOVEL.search(c["name"]):
                return str(c["name"])
        return unescape(title[: m.start()]).strip() or None

    def _posts(self) -> list[dict[str, Any]]:
        # The takedown check and the chapter read both need the posts: fetch them once.
        cached: list[dict[str, Any]] | None = getattr(self, "_post_cache", None)
        if cached is None:
            cached = super()._posts()
            self._post_cache = cached
        return cached

    def _takedown_novels(self) -> set[str]:
        """Names of novels with a takedown or drop notice: a Notice post with that title under the novel's category."""
        names: set[str] = set()
        for post in self._posts():
            cats = [unescape(c["name"]) for c in (post.get("categories") or {}).values()]
            if "Notice" in cats and _TAKEDOWN.search(unescape(post.get("title") or "")):
                names.update(c for c in cats if not _NON_NOVEL.search(c))
        return names

    def _series_pages(self, slug: str, name: str) -> list[str]:
        """Candidate series pages, best first: the home-menu page whose path slug or link text is the
        category's slug or name; else the only menu page extending the slug; else the only one the
        slug abbreviates. Then the blog's own page at the slug."""
        hosts = {urlparse(u).netloc for u in self.base_url}
        menu: dict[str, set[str]] = {}  # page URL -> its path slug and link-text slug
        for a in self.get_soup(self.home_url).select("a[href]"):
            href = str(a["href"]).split("?")[0].split("#")[0].rstrip("/")
            parts = urlparse(href)
            seg = parts.path.strip("/")
            if parts.netloc in hosts and seg and "/" not in seg:
                menu.setdefault(href + "/", set()).update(
                    {seg, slugify(a.get_text(" ", strip=True))}
                )
        exact = [u for u, keys in menu.items() if keys & {slug, name}]
        ext = [u for u, keys in menu.items() if any(k.startswith(slug + "-") for k in keys)]
        abbr = [u for u, keys in menu.items() if any(_abbreviates(slug, k) for k in keys)]
        found: list[str] = []
        if exact:
            found.append(exact[0])
        elif len(ext) == 1:
            found.append(ext[0])
        elif len(abbr) == 1:
            found.append(abbr[0])
        found.append(f"{self.home_url.rstrip('/')}/{slug}/")
        return found

    def _read_metadata(self) -> None:
        slug = slugify(unquote(self.novel_url.rstrip("/").split("/")[-1]))
        for page in self._series_pages(slug, slugify(self.novel_title or "")):
            try:
                soup = self.get_soup(page)
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.info("No series page at %s: %s", page, e)
                continue
            body = soup.select_one("div.entry-content") or soup
            author = self._author(body)
            synopsis = self._synopsis(body)
            if not (author or synopsis):
                continue
            self.novel_author = author or self.novel_author
            self.novel_synopsis = synopsis or self.novel_synopsis
            self.novel_cover = self._cover(body, page) or self.novel_cover
            return

    def _author(self, body: PageSoup) -> str:
        m = _AUTHOR.search(body.get_text(" ", strip=True))
        return m.group(1).strip() if m else ""

    def _synopsis(self, body: PageSoup) -> str:
        for head in body.find_all(["p", "h1", "h2", "h3", "h4", "strong"]):
            if not _SYNOPSIS_HEAD.match(head.get_text(" ", strip=True)):
                continue
            start = head.closest("p") or head
            parts: list[str] = []
            for sib in cast(Tag, start.tag).find_next_siblings():
                if sib.name == "hr":
                    break
                text = sib.get_text(" ", strip=True)
                if not text:
                    continue
                if _SECTION_END.match(text):
                    break
                parts.append(text)
            return "\n".join(parts)
        return ""

    def _cover(self, body: PageSoup, page: str) -> str | None:
        for img in body.select("img"):
            src = str(img.get("data-orig-file") or img.get("src") or "")
            if "/wp-content/uploads/" in src:
                return urljoin(page, src)
        return None

    def _pages(self) -> list[dict[str, Any]]:
        """Every page of the blog (type=page), 100 per request, following the API's page handles."""
        host = urlparse(self.home_url).netloc
        pages: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for _ in range(_MAX_PAGES):
            url = (
                f"https://public-api.wordpress.com/rest/v1.1/sites/{host}/posts/"
                "?number=100&type=page&fields=ID,URL,date&order=ASC"
            )
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url)
            batch = data.get("posts") or []
            pages += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        return pages

    def _live_paths(self) -> set[str]:
        """Paths of the blog's live posts and pages: the posts listing plus the pages listing, read once."""
        cached: set[str] | None = getattr(self, "_live_cache", None)
        if cached is None:
            urls = [p["URL"] for p in self._posts()] + [p["URL"] for p in self._pages()]
            cached = {_path(str(u)) for u in urls if u}
            self._live_cache = cached
        return cached

    def _live_url(self, body: str, live: set[str]) -> str | None:
        """The chapter URL of a stub body: its live page on the wordpress.com host, or None when there is none.
        The stub's #PartN fragment is kept: parts of one page are separate chapters."""
        target = self._stub_target(body)
        p = _live_match(target, live)
        if not target or not p:
            return None
        return urlunparse(urlparse(target)._replace(path=p + "/"))

    def _dead_stub(self, body: str, live: set[str]) -> bool:
        """True when body is a 'Continue reading here' stub with no live page to read."""
        if not body or not _STUB.search(self.make_soup(body).get_text(" ", strip=True)):
            return False
        return self._live_url(body, live) is None

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        if self.novel_title in self._takedown_novels():
            raise LNException(f"{self.novel_title} was taken down by its translator")
        self._read_metadata()
        live = self._live_paths()
        kept, seen = [], set()
        for ch in self.chapters:
            body = self._bodies.get(ch.url, "")
            if self._dead_stub(body, live):
                # The stub's page is not live and does not redirect to one: deleted.
                self._bodies.pop(ch.url, None)
                continue
            if body and _STUB.search(self.make_soup(body).get_text(" ", strip=True)):
                self._bodies.pop(ch.url, None)
                live_url = self._live_url(body, live)
                if live_url is not None:
                    ch.url = live_url
            # Stubs that share one page hold the same text: keep the first.
            if ch.url in seen:
                continue
            seen.add(ch.url)
            m = _VOL.search(ch.title)
            if m:
                ch.volume = int(m.group(1))
                ch.title = ch.title[m.end() :].strip() or ch.title
            kept.append(ch)
        self.chapters = kept
        if not kept:
            raise LNException(f"No live chapters for {self.novel_url}")
        self.volumes = [
            Volume(id=i) for i in sorted({c.volume for c in kept if c.volume is not None})
        ]
        for i, ch in enumerate(kept, 1):
            ch.id = i
        # The core takes a missing synopsis from the last page's og:description: here the blog tagline
        # or a drop notice, never the novel's blurb. Clearing it leaves the synopsis empty.
        self.last_soup = None

    def _download_chapter_body(self, chapter: Chapter) -> str:
        try:
            html = super()._download_chapter_body(chapter)
        except Exception as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status in _GONE:
                raise LNException(f"Page gone ({status}): {chapter.url}") from e
            raise
        soup = self.make_soup(html)
        for el in list(soup.find_all(True)):
            text = el.get_text(" ", strip=True)
            if el.name in ("p", "div", "span") and len(text) < 60 and _NAVLINE.match(text):
                el.decompose()
        return str(soup)

    def _stub_target(self, html: str) -> str | None:
        """The page a 'Continue reading here' stub links to, on the wordpress.com host."""
        for a in self.make_soup(html).select("a[href]"):
            if _STUB.search(a.get_text(" ", strip=True)):
                p = urlparse(str(a["href"]))
                return urlunparse(p._replace(scheme="https", netloc=_HOST))
        return None
