"""kirikotranslations.wordpress.com: WordPress.com blog of fan translations of Japanese web novels.

Route: WordPress.com public API (wordpress_com). Each novel is a category. Browse lists the
categories with posts. The site also hosts manga, but on a separate blog, and its own
announcement and manga buckets are skipped by name. A novel's series page (a home-menu page)
gives the labelled lines Summary, Author and Status. The series page is found by slug, else
by the menu page that links to one of the novel's chapters.
"""

from __future__ import annotations

import difflib
from html import unescape
import re
from typing import Any

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)
from lncrawl.utils.source_tools import drop_matching, tag_text

# WordPress's default bucket, the site's announcement and teaser buckets, and manga/comic categories.
_NON_NOVEL = re.compile(
    r"^(?:uncategorized|no-category|announcements?|teasers?|manga|manhwa|manhua|comics?)$"
)
# Volume of a chapter title: 'At the Northern Fort V2C17', 'V6Ex3' (extras).
_VOL = re.compile(r"\bV(\d+)(?=C\d|Ex\d)")
_STATUS = (
    ("dropped", NovelStatus.cancelled),
    ("complete", NovelStatus.completed),
    ("ongoing", NovelStatus.ongoing),
    ("hiatus", NovelStatus.hiatus),
)
_SIMILAR = 0.85
_ARCHIVE = re.compile(r"/\d{4}/\d{2}/$")
# Navigation line closing a chapter body: '<–Previous Chapter | Next Chapter–>', '<–Previous
# Chapter | ToC'. The cleaner escapes '<' and '>' to entities before a body's text is tested,
# so both forms are allowed; the arrows, the dashes, a "Project Page" first link and an
# "(Arc N begins)" tail vary.
_NAV_LINK = (
    r"(?:(?:Previous|Next)\s+Chapter|ToC|Table of Contents|Project Page)"
    r"(?:\s*\([^)]{0,30}\))?"
)
_NAV = rf"^\s*(?:&lt;|<)?\W*{_NAV_LINK}(?:\s*\|\s*{_NAV_LINK})*\W*(?:&gt;|>)?\s*$"
# A body's first block, which often repeats the chapter title.
_FIRST_BLOCK = re.compile(r"^\s*<p>(.*?)</p>", re.DOTALL)
# How much subtitle a title line may add ('Chapter 8: Dragon Crystal Weapons') and still be one.
_SUBTITLE = 80
# A post that announces something instead of carrying a chapter.
_NOTICE = re.compile(r"^(?:notice|update|this is not a chapter)\b", re.IGNORECASE)
# A 'Label:' line of a series page ('RAW:', 'Author:'); a summary ends at the next one.
_LABEL = re.compile(r"^[A-Za-z][\w .'()-]{0,40}:")
# Hrefs of each menu page, read once per process: a novel whose slug misses reads all of them.
_MENU_HREFS: dict[Any, Any] = {}


def _flat(text: str) -> str:
    """A title reduced to its letters and digits, compared like the core's title line."""
    return re.sub(r"[\W_]+", "", unescape(re.sub(r"<[^>]+>", " ", text)).lower())


def _drop_heading(body: str, title: str) -> str:
    """Drop a leading block that opens with the chapter title, subtitle included.

    The post opens with its title as a heading ('Mt. Dragonends Chapter 8: <em>Dragon
    Crystal Weapons</em>'), which the core drops only on an exact title match.
    """
    want = _flat(title or "")
    match = _FIRST_BLOCK.match(body or "")
    if not want or not match or "<img" in match.group(0):
        return body
    got = _flat(match.group(1))
    if not got.startswith(want) or len(got) - len(want) > _SUBTITLE:
        return body
    rest = body[match.end() :]
    return rest if re.search(r"\w", re.sub(r"<[^>]+>", "", rest)) else body


def _label(texts: Any, name: str, block: Any = False) -> str:
    """Value of a 'Name: value' or 'Name' line in a series page.

    Without ``block`` the value is on the line or the next one. With it, the value is every
    line after the label up to the next 'Label:' line, joined by newlines (a summary).
    """
    for i, t in enumerate(texts):
        m = re.match(rf"^{name}\s*:?\s*(.*)$", t, re.IGNORECASE)
        if m:
            value = re.sub(r"\(taken from [^)]*\)", "", m.group(1)).strip()
            if block:
                parts = [value]
                for nxt in texts[i + 1 :]:
                    if _LABEL.match(nxt):
                        break
                    parts.append(nxt)
                return "\n".join(p for p in parts if p)
            if not value and i + 1 < len(texts):
                value = texts[i + 1]
            return value
    return ""


class KirikoTranslationsCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://kirikotranslations.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL
    # An earlier revision stored bodies with the nav line and the title line; both are
    # dropped in place, so upgrading does not refetch a chapter.
    version = 3

    def _download_chapter_body(self, chapter: Chapter) -> str:
        body = drop_matching(super()._download_chapter_body(chapter), _NAV)
        return _drop_heading(body, chapter.title)

    def novel_key(self, post: dict[str, Any]) -> str | None:
        if _NOTICE.match(unescape(post.get("title") or "").strip()):
            return None
        for c in (post.get("categories") or {}).values():
            if not self.non_novel_re.match(c["slug"]):
                return unescape(c["name"]).strip()
        return None

    def _page_for(self, cat: dict[str, Any], pages: Any) -> str:
        """Every novel category is listed at its category URL, which is what chapters are read by."""
        return f"{self.home_url}category/{cat['slug']}/"

    def _series_by_slug(self, slug: str, pages: dict[str, str]) -> str | None:
        """Menu page with the same slug, else the most similar menu slug."""
        if slug in pages:
            return pages[slug]
        best = max(
            pages,
            key=lambda s: difflib.SequenceMatcher(None, slug, s).ratio(),
            default=None,
        )
        if best and difflib.SequenceMatcher(None, slug, best).ratio() >= _SIMILAR:
            return pages[best]
        return None

    def _page_hrefs(self, page: str) -> Any:
        if page not in _MENU_HREFS:
            soup = self.get_soup(page)
            _MENU_HREFS[page] = frozenset(
                str(a["href"]).split("?")[0].split("#")[0].rstrip("/")
                for a in soup.select("a[href]")
            )
        return _MENU_HREFS[page]

    def _series_by_links(self, post_urls: Any, pages: Any) -> Any:
        """Menu page that links to the most of the novel's chapters (a name that slug matching misses)."""
        urls = {u.rstrip("/") for u in post_urls}
        best, best_hits = None, 0
        # Dated archive pages (sidebar '/2018/06/') link to many chapters but are not series pages.
        for page in dict.fromkeys(p for p in pages.values() if not _ARCHIVE.search(p)):
            hits = self._page_hrefs(page) & urls
            if len(hits) > best_hits:
                best, best_hits = page, len(hits)
        return best

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        slug = self.novel_url.rstrip("/").split("/")[-1]
        pages = self._menu_pages()
        page = self._series_by_slug(slug, pages) or self._series_by_links(
            [ch.url for ch in self.chapters], pages
        )
        soup = self.get_soup(page) if page else None
        body = soup.select_one("div.entry-content") if soup else None
        texts = [tag_text(el) for el in body.find_all(recursive=False)] if body else []

        # The blurb sits after the 'Summary' label, on the same line or the next.
        self.novel_synopsis = _label(texts, "Summary", block=True)
        self.novel_author = re.sub(r"\s*\(.*?\)", "", _label(texts, "Author")).strip()
        status = _label(texts, "Status").lower()
        self.status = next((s for word, s in _STATUS if word in status), NovelStatus.unknown)
        if (
            not status
            and body
            and re.search(r"\bdropped\b", body.get_text(" ", strip=True), re.IGNORECASE)
        ):
            self.status = NovelStatus.cancelled
        # The blog's own avatar is the page's og:image, so the cover is the series page's first image.
        img = body.select_one("img") if body else None
        self.novel_cover = self.image_url(img, page) if img else None

        # Volume from the chapter title ('V2C17'); a title without it keeps the previous chapter's volume.
        vol = 1
        for ch in self.chapters:
            m = _VOL.search(ch.title)
            if m:
                vol = int(m.group(1))
            ch.volume = vol
        self.volumes = [
            Volume(id=i)
            for i in sorted({ch.volume for ch in self.chapters if ch.volume is not None})
        ]
