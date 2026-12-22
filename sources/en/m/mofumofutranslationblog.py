"""mofumofutranslationblog.wordpress.com - fan translations, WordPress.com.

Chapters are WordPress.com pages, not category posts, so the category template
does not apply. A novel is a top-level page (``/<novel>/``) that links to its own
chapter pages in reading order.

Catalog: the novels are the site's top-level pages that link to chapter pages;
menu, announcement and list pages link to none and are left out. Chapter pages
are recognised by their slug (``...-volume-<n>-<part>``, where the part is a
chapter, a prologue, an epilogue or another unnumbered part).

Quirks handled here:
- Chapter pages are grouped by volume (from the slug); the volume names are the
  site's "Volume N: <name>" headings on the novel page when present.
- Chapter titles are the site's own part names ("Prologue", "Chapter 3").
  Unnumbered parts that repeat across volumes get their volume appended.
- Navigation runs ("Previous Chapter Main Page Next Chapter") are removed from
  inside paragraphs as well as from whole paragraphs.
"""

from collections import Counter
from html import unescape
import logging
import re
from typing import Any, Dict, List
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import sub_text

logger = logging.getLogger(__name__)

_CHAPTER_SLUG = re.compile(r"-volume-(\d+)-([a-z][a-z0-9]*(?:-[a-z0-9]+)*)$")
_NAV_LINE = re.compile(
    r"^\s*(?:Main Page|Next Chapter|Previous Chapter|Prev Chapter|Next|Previous|Prev|Table of Contents)\s*$",
    re.IGNORECASE,
)
_NAV_PHRASE = r"(?:(?:Previous|Prev|Next)\s+Chapter|Main\s+Page|Table\s+of\s+Contents)"
_NAV_RUN = re.compile(
    rf"{_NAV_PHRASE}(?:\s*[|/·•→>-]*\s*(?:{_NAV_PHRASE}|Previous|Prev|Next))*",
    re.IGNORECASE,
)
_ARROW_LINE = re.compile(r"(?:->|→)\s*$")
# whole path segments of WordPress system and archive pages (not novels)
_SKIP_SEGMENT = re.compile(r"wp-[a-z.-]*|category|tag|author|page|feed|search|\d{4}", re.IGNORECASE)


def _part_title(part: str) -> str:
    """'chapter-4-2' -> 'Chapter 4.2'; 'prologue' -> 'Prologue'."""
    m = re.fullmatch(r"chapter-(\d+(?:-\d+)*)", part)
    if m:
        return "Chapter " + m.group(1).replace("-", ".")
    return part.replace("-", " ").capitalize()


class MofuMofuTranslationCrawler(SoupTemplate):
    base_url = ["https://mofumofutranslationblog.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._novels_cache: Any = None

    # -- site structure ------------------------------------------------ #

    def _path(self, href: str) -> Any:
        href = (href or "").split("#")[0].split("?")[0]
        if not href.startswith(self.scraper.origin):
            return None
        return href[len(self.scraper.origin) :].strip("/")

    def _slug_of(self, href: str) -> Any:
        """Slug of a top-level page on this site."""
        path = self._path(href)
        if not path or "/" in path or _SKIP_SEGMENT.fullmatch(path):
            return None
        return path

    def _chapter_slug_of(self, href: str) -> Any:
        """Last path segment of a page link, so nested URLs like /<novel>/<chapter>/ work."""
        path = self._path(href)
        if not path or _SKIP_SEGMENT.fullmatch(path.split("/")[0]):
            return None
        return path.rsplit("/", 1)[-1]

    def _novel_page(self, slug: str) -> Any:
        soup = self.scraper.get_soup(f"{self.scraper.origin}{slug}/")
        body = soup.select_one(".entry-content") or soup.select_one("body") or soup
        text = body.get_text(" ", strip=True)

        seen = set()
        chapters: List[Any] = []
        for a in body.select("a[href]"):
            cslug = self._chapter_slug_of(str(a.get("href") or ""))
            if not cslug or cslug == slug or cslug in seen:
                continue
            m = _CHAPTER_SLUG.search(cslug)
            if not m:
                continue
            seen.add(cslug)
            chapters.append((cslug, int(m.group(1)), m.group(2)))
        if not chapters:
            return None

        vol_names: Dict[int, str] = {}
        for el in body.find_all(["h1", "h2", "h3", "h4", "h5", "p", "strong"]):
            hm = re.match(r"\s*Volume\s+(\d+)\s*[:：]\s*(.+)", el.get_text(" ", strip=True))
            if hm and int(hm.group(1)) not in vol_names:
                vol_names[int(hm.group(1))] = hm.group(2).strip()

        author = re.search(
            r"Author\s*:\s*(.+?)\s*(?=Illustrator|Artist|Synopsis|Story Synopsis|Contents|Volume \d|$)",
            text,
        )
        synopsis = re.search(
            r"Synopsis\s*:?\s*(.+?)\s*(?=Volume \d|Contents|Characters introduction|Share this|$)",
            text,
        )
        title_tag = soup.select_one("title")
        raw_title = title_tag.get_text(" ", strip=True) if title_tag else ""
        title = unescape(raw_title).split(" | ")[0].strip() if raw_title else slug

        return {
            "slug": slug,
            "url": f"{self.scraper.origin}{slug}/",
            "title": title,
            "author": author.group(1).strip() if author else "",
            "synopsis": synopsis.group(1).strip() if synopsis else "",
            "vol_names": vol_names,
            "chapters": chapters,
        }

    def _novels(self) -> List[Dict[str, Any]]:
        if self._novels_cache is not None:
            return self._novels_cache
        home = self.scraper.get_soup(self.scraper.origin)
        seen = set()
        out: List[Any] = []
        for a in home.select("a[href]"):
            slug = self._slug_of(str(a.get("href") or ""))
            if not slug or slug in seen or _CHAPTER_SLUG.search(slug):
                continue
            seen.add(slug)
            page = self._novel_page(slug)
            if page:
                out.append(page)
        self._novels_cache = out
        return out

    # -- template hooks ------------------------------------------------ #

    def search(self, query: str) -> List[SearchResult]:
        q = query.lower()
        return [
            SearchResult(title=n["title"], url=n["url"], info=f"{len(n['chapters'])} chapters")
            for n in self._novels()
            if q in n["title"].lower()
        ][:50]

    def read_novel(self, novel: Novel) -> None:
        slug = urlparse(novel.url).path.strip("/").split("/")[0]
        page = self._novel_page(slug)
        if not page:
            raise LNException(f"Not a novel page: {novel.url}")

        novel.title = page["title"]
        novel.author = page["author"]
        novel.synopsis = page["synopsis"]

        vols: Dict[int, Any] = {}
        rows: List[Any] = []
        for cslug, vol, part in page["chapters"]:
            if vol not in vols:
                name = page["vol_names"].get(vol, f"Volume {vol}")
                vols[vol] = novel.add_volume(id=vol, title=name)
            rows.append((cslug, vol, _part_title(part)))
        repeated = Counter(title for _, _, title in rows)
        for i, (cslug, vol, title) in enumerate(rows, start=1):
            if not title.startswith("Chapter ") and repeated[title] > 1:
                title = f"{title} (Volume {vol})"
            novel.add_chapter(
                id=i,
                url=f"{self.scraper.origin}{cslug}/",
                title=title,
                volume=vol,
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        entry = soup.select_one(".entry-content")
        if not entry:
            raise LNException(f"No content at {chapter.url}")
        for p in entry.select("p"):
            text = p.get_text(" ", strip=True)
            if _NAV_LINE.match(text) or (len(text) < 60 and _ARROW_LINE.search(text)):
                p.decompose()
        chapter.body = sub_text(self.cleaner.extract_contents(entry), _NAV_RUN, "")
