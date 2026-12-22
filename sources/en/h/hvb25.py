"""hvb25.blogspot.com (Lazy_Writer): English fan translations on Blogger.

Catalog route: the static-pages feed, not the label list. The four labels
cover only three novels ("6Y", "DHM", "Soda Sis" -- opaque codes or a short
title -- plus "Isekai", a genre label that is the sole label of one
single-chapter novel), while two further novels have chapter posts with no
label at all. All six novel pages of the pages feed (minus the site's
Projects/About/Support pages, already excluded by the template) have at
least one full chapter post, so the catalog is rebuilt from the pages:
each post is assigned to the novel page its body links back to as "Index"
(the one post whose Index link was pasted as a Blogger edit URL is caught
by a fallback: its post title contains the page title as a contiguous
word run). No code label is ever mapped to a title by hand; a new post
linking to a page joins that novel with no code change. A page that no
post links to does not appear.

Novel URLs are therefore the ``/p/<slug>.html`` pages (a novel URL has no
label to address two of the six novels by); a ``/search/label/<label>``
URL is also accepted and resolved to its page through the template rule.

Chapter titles come from the post titles with the novel-name prefix cut
at the chapter marker ("<Title>: Chapter 2 - ..." -> "Chapter 2 - ...").
Posts whose title is only the novel name (the later chapters of the
longest novel, and two single-chapter novels) take the heading inside
the body instead ("Chapter 16 - ...", "v1c1 - ...", a bare "Chapter 1"
paragraph), as do bare "Chapter N" post titles, which gain their subtitle
from the body heading. Volume headings are read from the novel page's
table of contents in document order; posts the (stale) table of contents
does not list yet inherit their reading-order predecessor's volume,
except after the last table-of-contents-linked post, where they follow
the next volume heading. All 49 posts enumerated were free full text
(500+ words each), with no locked or MTL markers.

The novel pages are index-only (chapter links, no cover, synopsis,
author, status or tags anywhere on the site), so that metadata stays
empty and the status unknown. The only credit the feeds carry is the
blog author name, repeated on every entry; it is reported as the
translator. Bodies drop the trailing Prev/Index/Next navigation line and
the "Join Us on Patreon" footer found on some chapters.
"""

from __future__ import annotations

from collections import Counter
import logging
import re
from typing import Any, cast
from urllib.parse import unquote_plus

from bs4 import BeautifulSoup, Tag

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import (
    _MAX_PAGES,
    BloggerLabelTemplate,
    _alt_link,
    _publish_order,
)

logger = logging.getLogger(__name__)

_PAGE_LINK_RE = re.compile(r"/p/([^\"'#?<>\s/]+\.html)")
#: the chapter marker a post title (or body heading) is cut at
_MARKER_RE = re.compile(
    r"\b(?:chapter|chap\.?|ch\.?|prologue|epilogue|introduction|v\d+\s*c\d+)\b",
    re.IGNORECASE,
)
_MARKER_START_RE = re.compile(
    r"^\s*(?:chapter|chap\.?|ch\.?|prologue|epilogue|introduction|v\d+\s*c\d+)\b",
    re.IGNORECASE,
)
_BARE_CHAPTER_RE = re.compile(r"^(?:chapter|chap\.?|ch\.?)\s*\d+\s*$", re.IGNORECASE)
_NUMBER_RE = re.compile(r"\b(?:chapter|chap\.?|ch\.?)\s*(\d+)|^\s*v\d+\s*c(\d+)", re.IGNORECASE)
_VOLUME_HEADING_RE = re.compile(r"^Volume\s+(\d+)\s*(?:[:\-–—]\s*(.*))?$", re.IGNORECASE)
_NAV_WORD = r"(?:prev(?:ious)?|index|next|home|table of contents)"
_CHROME_RE = re.compile(
    rf"(?:[\s|:\-–—]*{_NAV_WORD}(?:[\s|:\-–—]+{_NAV_WORD})*[\s|:\-–—]*)"
    r"|join us on patreon\s*:?\s*(?:patreon\.com/\S*)?"
    r"|patreon\.com/\S+",
    re.IGNORECASE,
)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _has_run(words: list[str], phrase: list[str]) -> bool:
    n = len(phrase)
    return n > 0 and any(words[i : i + n] == phrase for i in range(len(words) - n + 1))


def _entry_title(entry: dict[str, Any]) -> str:
    return str((entry.get("title") or {}).get("$t", "") or "").strip()


def _entry_link(entry: dict[str, Any]) -> str:
    return _alt_link(entry) or ""


def _entry_content(entry: dict[str, Any]) -> str:
    return str((entry.get("content") or {}).get("$t", "") or "")


def _heading_title(content: str) -> str:
    """The body's own chapter heading: the first h1-h4 whose text starts
    with a chapter marker, else the shortest element that does (a bare
    "Chapter 1" paragraph). Story text opening with such a word is far
    longer than the 160-character cap."""
    soup = BeautifulSoup(content, "html.parser")
    for el in soup.find_all(["h1", "h2", "h3", "h4"]):
        text = _clean(el.get_text(" ", strip=True))
        if 0 < len(text) <= 160 and _MARKER_START_RE.match(text):
            return text
    best: tuple[int, int, str] | None = None
    for i, el in enumerate(soup.find_all(True)):
        text = _clean(el.get_text(" ", strip=True))
        if 0 < len(text) <= 160 and _MARKER_START_RE.match(text):
            cand = (len(text), i, text)
            if best is None or cand < best:
                best = cand
    return best[2] if best else ""


class Hvb25Crawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://hvb25.blogspot.com/"]
    language = "en"
    locked_re = re.compile(
        r"Get instant access to all chapters|This chapter is locked"
        r"|chapter is locked|locked chapter|unlock (?:this|the) chapter"
        r"|buy access to this (?:chapter|content)|insufficient coins?",
        re.IGNORECASE,
    )

    # -- pages feed (titles for the template, content for volumes) ----- #

    def pages(self) -> dict[str, str]:
        """Static pages feed: slug -> title, keeping each page's content
        alongside for the volume table of contents."""
        cache = self._cache()
        if cache["pages"] is None:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/pages/default?alt=json&max-results=500"
            )
            titles: dict[str, str] = {}
            contents: dict[str, str] = {}
            for e in data.get("feed", {}).get("entry") or []:
                link = _alt_link(e) or ""
                if "/p/" in link:
                    slug = link.rsplit("/p/", 1)[-1]
                    titles[slug] = e.get("title", {}).get("$t", "").strip()
                    contents[slug] = e.get("content", {}).get("$t", "") or ""
            cache["pages"] = titles
            cache["page_content"] = contents
        return cast(dict[str, str], cache["pages"])

    def _page_content(self, slug: str) -> str:
        self.pages()
        contents = cast(dict[str, str], self._cache().get("page_content") or {})
        return contents.get(slug, "")

    # -- post enumeration and page assignment -------------------------- #

    def _all_posts(self) -> list[dict[str, Any]]:
        """Every post, full-content feed walk (newest first), capped and
        cached per host for 12 h like the template caches."""
        cache = self._cache()
        cached = cache.get("all_posts")
        if cached is not None:
            return cast(list[dict[str, Any]], cached)
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        total = 0
        start = 1
        for _ in range(_MAX_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default?alt=json&max-results=150&start-index={start}"
            )
            feed = data.get("feed", {}) or {}
            if not total:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for entry in batch:
                link = _entry_link(entry)
                if link and link not in seen:
                    seen.add(link)
                    entries.append(entry)
                    new += 1
            start += len(batch)
            if not batch or new == 0 or (total and len(seen) >= total):
                break
        if total and len(seen) < total:
            logger.warning(
                "Stopped after %d pages: only %d of %d posts read",
                _MAX_PAGES,
                len(seen),
                total,
            )
        cache["all_posts"] = entries
        return entries

    def _post_page_slug(self, entry: dict[str, Any], pages: dict[str, str]) -> str | None:
        """The novel page a post belongs to, in tiers: the /p/ page its
        "Index" anchors link to (most linked first, document order
        breaking ties), else the most linked /p/ page anywhere in the
        body, else the page whose title is a contiguous word run in the
        post title."""

        def _eligible(slug: str) -> bool:
            return slug in pages and not self.excluded_page_re.search(slug.removesuffix(".html"))

        index_counts: Counter[str] = Counter()
        index_first: dict[str, int] = {}
        soup = BeautifulSoup(_entry_content(entry), "html.parser")
        for pos, anchor in enumerate(soup.find_all("a")):
            if _clean(anchor.get_text(" ", strip=True)).casefold() != "index":
                continue
            m = _PAGE_LINK_RE.search(str(anchor.get("href") or ""))
            if not m or not _eligible(m.group(1)):
                continue
            index_counts[m.group(1)] += 1
            index_first.setdefault(m.group(1), pos)
        if index_counts:
            return min(index_counts, key=lambda s: (-index_counts[s], index_first[s]))
        counts: Counter[str] = Counter(_PAGE_LINK_RE.findall(_entry_content(entry)))
        candidates = [(n, s) for s, n in counts.items() if _eligible(s)]
        if candidates:
            return max(candidates)[1]
        title_words = _words(_entry_title(entry))
        best: tuple[int, str] | None = None
        for slug, title in pages.items():
            if self.excluded_page_re.search(slug.removesuffix(".html")):
                continue
            page_words = _words(title)
            if _has_run(title_words, page_words):
                cand = (len(page_words), slug)
                if best is None or cand > best:
                    best = cand
        return best[1] if best else None

    def _novel_posts(self) -> dict[str, list[dict[str, Any]]]:
        """Novel page slug -> its posts, assignment as in _post_page_slug."""
        cache = self._cache()
        cached = cache.get("novel_posts")
        if cached is not None:
            return cast(dict[str, list[dict[str, Any]]], cached)
        pages = self.pages()
        groups: dict[str, list[dict[str, Any]]] = {}
        for entry in self._all_posts():
            slug = self._post_page_slug(entry, pages)
            if slug is None:
                logger.warning(
                    "Post %s links to no novel page; skipped",
                    _entry_link(entry) or _entry_title(entry),
                )
                continue
            groups.setdefault(slug, []).append(entry)
        cache["novel_posts"] = groups
        return groups

    def _catalog_rows(self) -> list[dict[str, str]]:
        groups = self._novel_posts()
        return [
            {
                "slug": slug,
                "title": self._clean_page_title(title),
                "url": f"{self.home_url}p/{slug}",
            }
            for slug, title in self.pages().items()
            if slug in groups
        ]

    # -- catalog ------------------------------------------------------- #

    def search(self, query: str) -> list[SearchResult]:
        words = query.lower().split()
        if not words:
            return []
        results = []
        for row in self._catalog_rows():
            text = f"{row['title']} {row['slug']}".lower()
            if all(w in text for w in words):
                results.append(SearchResult(title=row["title"], url=row["url"]))
        return results[:50]

    # -- novel --------------------------------------------------------- #

    def _novel_slug(self) -> str:
        m = re.search(r"/p/([^\"/?#]+(?:\.html)?)", self.novel_url)
        if m:
            slug = m.group(1)
            if not slug.endswith(".html"):
                slug += ".html"
            if slug in self.pages():
                return slug
            raise LNException(f"No novel page {slug} on this site")
        m = re.search(r"/search/label/([^/?#]+)", self.novel_url)
        if m:
            label = unquote_plus(m.group(1))
            slug = self.novel_page_slug(label)
            if slug:
                return slug
            raise LNException(f"Label {label!r} links to no novel page")
        raise LNException(f"Expected a /p/<slug>.html page or /search/label/ URL: {self.novel_url}")

    def _chapter_title(self, entry: dict[str, Any], heading: str) -> str:
        raw = _clean(_entry_title(entry))
        marker = _MARKER_RE.search(raw)
        remainder = _clean(raw[marker.start() :]) if marker else ""
        if remainder and not _BARE_CHAPTER_RE.match(remainder):
            return remainder.strip(" -–—:|")
        if heading:
            return _clean(heading).strip(" -–—:|")
        return remainder or raw.strip(" -–—:|")

    @staticmethod
    def _sort_number(raw_title: str, heading: str) -> int:
        for text in (raw_title, heading):
            m = _NUMBER_RE.search(text or "")
            if m:
                return int(m.group(1) or m.group(2))
        return 0

    def _volume_map(self, slug: str, entries: list[dict[str, Any]]) -> dict[str, tuple[int, str]]:
        """Post link -> (volume number, volume title) from the novel
        page's table of contents, in document order. Posts the page does
        not list yet inherit their reading-order predecessor's volume,
        except posts after the last table-of-contents-linked post (a
        trailing gap), which take the first volume heading that follows
        that predecessor in the page. {} unless the page gives at least
        two volumes with chapters."""
        content = self._page_content(slug)
        if not content:
            return {}
        links = {_entry_link(e).rstrip("/"): e for e in entries}
        soup = self.raw_make_soup(content)
        elements = soup.find_all(True)

        def _heading(el: Tag) -> tuple[int, str] | None:
            m = _VOLUME_HEADING_RE.match(_clean(el.get_text(" ", strip=True)))
            if not m:
                return None
            # leaf-most match only: ancestors wrap the same heading text
            for sub in el.find_all(True):
                if _VOLUME_HEADING_RE.match(_clean(sub.get_text(" ", strip=True))):
                    return None
            subtitle = _clean(m.group(2) or "").strip(" -–—:|")
            number = int(m.group(1))
            title = f"Volume {number}: {subtitle}" if subtitle else f"Volume {number}"
            return number, title

        headings: list[tuple[int, int, str]] = []  # (position, number, title)
        toc_links: list[tuple[int, str]] = []  # (position, link)
        for pos, el in enumerate(elements):
            found = _heading(el)
            if found:
                headings.append((pos, found[0], found[1]))
            if el.name == "a":
                href = str(el.get("href") or "").rstrip("/")
                if href in links:
                    toc_links.append((pos, href))
        if len({n for _, n, _ in headings}) < 2 or not toc_links:
            return {}
        by_link: dict[str, tuple[int, str]] = {}
        link_pos: dict[str, int] = {}
        heading_iter = iter(headings)
        next_heading = next(heading_iter, None)
        current: tuple[int, str] | None = None
        for pos, link in toc_links:
            while next_heading is not None and next_heading[0] <= pos:
                current = (next_heading[1], next_heading[2])
                next_heading = next(heading_iter, None)
            if current is not None:
                by_link[link] = current
                link_pos[link] = pos
        # posts missing from the table of contents, in reading order
        predecessor: tuple[int, str] | None = None
        for entry in entries:
            link = _entry_link(entry).rstrip("/")
            if link in by_link:
                predecessor = (link_pos[link], link)
                continue
            if predecessor is None:
                if headings:
                    by_link[link] = (headings[0][1], headings[0][2])
                continue
            trailing = not any(pos > predecessor[0] for pos, _ in toc_links)
            following = [h for h in headings if h[0] > predecessor[0]] if trailing else []
            if following:
                _, number, title = following[0]
                by_link[link] = (number, title)
            elif predecessor[1] in by_link:
                by_link[link] = by_link[predecessor[1]]
        if len({n for n, _ in by_link.values()}) < 2:
            return {}
        return by_link

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        slug = self._novel_slug()
        page_title = self.pages().get(slug)
        if not page_title:
            raise LNException(f"No novel page {slug} on this site")
        novel.title = self._clean_page_title(page_title)
        entries = list(self._novel_posts().get(slug) or [])
        if not entries:
            raise LNException(f"No posts link to novel page {slug}")
        rows: list[tuple[dict[str, Any], str, int]] = []
        for e in entries:
            heading = _heading_title(_entry_content(e))
            number = self._sort_number(_entry_title(e), heading)
            rows.append((e, heading, number))
        rows.sort(key=lambda r: (_publish_order(r[0]), r[2]))
        entries = [r[0] for r in rows]
        heading_by_link = {_entry_link(r[0]).rstrip("/"): r[1] for r in rows}

        volume_map = self._volume_map(slug, entries)
        volumes: list[Volume] = []
        seen_volumes: set[int] = set()
        for e in entries:
            link = _entry_link(e)
            if not link:
                continue
            title = self._chapter_title(e, heading_by_link.get(link.rstrip("/"), ""))
            if volume_map:
                vol_id, vol_title = volume_map[link.rstrip("/")]
                if vol_id not in seen_volumes:
                    seen_volumes.add(vol_id)
                    volumes.append(Volume(id=vol_id, title=vol_title))
            else:
                vol_id = 1
            chapter = Chapter(id=len(novel.chapters) + 1, title=title, url=link, volume=vol_id)
            if re.match(r"^\s*prologue\b", title, re.IGNORECASE):
                chapter.update(kind="prologue")
            elif re.match(r"^\s*epilogue\b", title, re.IGNORECASE):
                chapter.update(kind="epilogue")
            elif re.match(r"^\s*introduction\b", title, re.IGNORECASE):
                chapter.update(kind="notice")
            novel.chapters.append(chapter)
        if not novel.chapters:
            raise LNException(f"No posts under novel page {slug}")
        novel.volumes = volumes if volumes else [Volume(id=1)]
        novel.status = NovelStatus.unknown.value

        authors: Counter[str] = Counter()
        for e in entries:
            for a in e.get("author") or []:
                name = _clean(str((a.get("name") or {}).get("$t", "") or ""))
                if name:
                    authors[name] += 1
        if authors:
            novel.translators = [authors.most_common(1)[0][0]]

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        text = body.get_text(" ", strip=True)
        if self.locked_re and self.locked_re.search(text):
            raise LNException(f"Locked chapter: {chapter.url}")
        if len(text.split()) < 150 and len(body.find_all("img")) >= 10:
            raise LNException(f"Image-only chapter: {chapter.url}")
        for tag in body.find_all(["script", "style", "iframe", "form", "ins"]):
            tag.decompose()
        elements = body.find_all(["p", "div", "span"])
        texts = [_clean(el.get_text(" ", strip=True)) for el in elements]
        for el, el_text in zip(elements, texts):
            if getattr(el, "decomposed", False):
                continue
            if 0 < len(el_text) <= 250 and _CHROME_RE.fullmatch(el_text):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return
