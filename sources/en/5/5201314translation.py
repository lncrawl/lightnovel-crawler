"""5201314translation.wordpress.com (5201314 Translation) — English translations of Chinese novels.

WordPress.com blog (theme pub). Novels are listed on ``/completed/`` and
``/ongoing/``. Each novel post links its chapter posts (``/YYYY/MM/DD/<slug>/``)
in ``.entry-content``. "One shot" entries whose text is an external Google Docs
link have no in-site chapter list and are skipped.
"""

import logging
import re
from typing import Dict, Iterable, List, Optional, Tuple

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    SoupTemplate,
    Volume,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_LISTS = (("completed/", NovelStatus.completed.value), ("ongoing/", NovelStatus.ongoing.value))
_DATED_RE = re.compile(r"/\d{4}/\d{2}/\d{2}/[^/]+/?$")
# Announcement and rules posts share the post format but are not chapters. Matched on the whole slug
# only, so a novel whose title merely starts with "rules" is kept.
_NOT_CHAPTER_SLUG_RE = re.compile(
    r"^(announcements?|rules)(-\d{4})?(-(update|guidelines|and-guidelines))?$",
    re.IGNORECASE,
)
# Novel pages list their chapters after a "Main Story" heading; links above it (rules, role sheets) are
# not chapters. A page without the heading keeps every link.
_MAIN_STORY_RE = re.compile(r"main\s+story", re.IGNORECASE)
# On the completed/ongoing lists, series entries follow a "Series" heading and one-shot entries follow
# a "One shot" heading. One-shots are not novels in the catalog.
_SERIES_RE = re.compile(r"series\b", re.IGNORECASE)
_ONE_SHOT_RE = re.compile(r"one[\s-]?shots?", re.IGNORECASE)
# Chapter nav line at the end of a body: "PREV TOC NEXT".
_NAV_LINE_RE = re.compile(r"^\s*((prev|previous|next|toc)\s*)+$", re.IGNORECASE)
# Novel pages title themselves "<Title> TOC"; the suffix is not part of the title.
_TOC_SUFFIX_RE = re.compile(r"[\s–\-~|:]*\b(table\s+of\s+contents?|toc)\s*$", re.IGNORECASE)
# A chapter body that is only a link to an off-site copy (e.g. a Google Docs file) has little other text.
_URL_RE = re.compile(r"https?://\S+")
_OFFSITE_MAX_PROSE = 60


def _is_announcement_slug(slug: str) -> bool:
    """True only when the whole slug matches a known announcement/rules post pattern."""
    return _NOT_CHAPTER_SLUG_RE.fullmatch(slug) is not None


class Translation5201314Crawler(SoupTemplate):
    base_url = ["https://5201314translation.wordpress.com/"]
    language = "en"
    can_search = True

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    # -- helpers ------------------------------------------------------- #

    def _series_links(self, soup: PageSoup) -> List[Tuple[str, str]]:
        """(url, title) of the series entries on a completed/ongoing list page."""
        out: List[Tuple[str, str]] = []
        for article in soup.select("article"):
            one_shot = False
            for el in article.select("p, a"):
                if el.name == "p":
                    text = el.get_text(" ", strip=True)
                    if _ONE_SHOT_RE.fullmatch(text):
                        one_shot = True
                    elif _SERIES_RE.match(text):
                        one_shot = False
                elif el.name == "a" and el.get("href") and not one_shot:
                    href = str(el["href"]).split("?")[0]
                    text = el.get_text(" ", strip=True)
                    if text and href.startswith(self._home) and _DATED_RE.search(href):
                        out.append((href, text))
        return out

    def _has_in_site_chapters(self, url: str) -> bool:
        """True when the novel's post links chapter posts on this site (not only an external reader)."""
        content = self.scraper.get_soup(url).select_one(".entry-content")
        if not content:
            return False
        for a in content.select("a[href]"):
            href = str(a["href"]).split("?")[0]
            if href != url and href.startswith(self._home) and _DATED_RE.search(href):
                return True
        return False

    def _novel_map(self) -> Dict[str, Tuple[str, str]]:
        hit = getattr(self, "_novel_map_cache", None)
        if hit is not None:
            return hit

        found: Dict[str, Tuple[str, str]] = {}
        for path, status in _LISTS:
            soup = self.scraper.get_soup(f"{self._home}{path}")
            for href, text in self._series_links(soup):
                if href not in found and self._has_in_site_chapters(href):
                    found[href] = (status, text)
        if not found:
            raise LNException("No novels found on the completed/ongoing lists")
        self._novel_map_cache = found
        return found

    # -- search --------------------------------------------------------- #

    def _catalog(self) -> List[SearchResult]:
        return [
            SearchResult(title=title, url=url, info=status)
            for url, (status, title) in self._novel_map().items()
        ]

    def search(self, query: str) -> Iterable[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    # -- novel --------------------------------------------------------- #

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        novel_url = novel.url.split("?")[0]
        _status, listed_title = self._novel_map().get(novel_url, (NovelStatus.unknown.value, ""))
        title_el = soup.select_one("h1.entry-title, h1")
        title = (title_el.get_text(" ", strip=True) if title_el else "") or listed_title
        novel.title = _TOC_SUFFIX_RE.sub("", title).strip()
        if not novel.title:
            raise LNException(f"No title on {novel_url}")

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            novel.cover_url = self.absolute_url(og["content"], page_url=novel.url)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        content = soup.select_one(".entry-content")
        if not content:
            return
        m = re.search(r"Author\s*[:：]\s*([^\n|]+)", content.get_text("\n", strip=True))
        if m:
            novel.author = m.group(1).strip()

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        content = soup.select_one(".entry-content")
        if not content:
            return
        # Blurb: paragraphs above the "Status :" line (the chapter links come after it).
        blurb: List[str] = []
        for p in content.find_all("p"):
            text = p.get_text(" ", strip=True)
            if re.match(r"Status\s*[:：]", text) or p.find("a", href=True):
                break
            if text:
                blurb.append(text)
        novel.synopsis = "\n".join(blurb)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        novel_url = novel.url.split("?")[0]
        status, _title = self._novel_map().get(novel_url, (NovelStatus.unknown.value, ""))
        novel.status = status

    def select_chapter_tags(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> Iterable[PageSoup]:
        content = tag.select_one(".entry-content")
        if not content:
            raise LNException(f"No novel content on {novel.url}")
        novel_url = novel.url.split("?")[0]

        has_main = any(
            _MAIN_STORY_RE.fullmatch(p.get_text(" ", strip=True)) for p in content.find_all("p")
        )
        in_main = not has_main
        seen = set()
        skipped = 0
        anchors: List[PageSoup] = []
        for el in content.find_all(["p", "a"]):
            if el.name == "p":
                if _MAIN_STORY_RE.fullmatch(el.get_text(" ", strip=True)):
                    in_main = True
                continue
            if not el.get("href"):
                continue
            href = str(el["href"]).split("?")[0]
            text = el.get_text(" ", strip=True)
            if not text or href in seen or href == novel_url:
                continue
            if not href.startswith(self._home) or not _DATED_RE.search(href):
                continue
            seen.add(href)
            if not in_main:
                continue
            slug = href.rstrip("/").rsplit("/", 1)[-1]
            if _is_announcement_slug(slug):
                skipped += 1
                logger.debug("Skipped announcement/rules post %r on %s", slug, novel_url)
                continue
            anchors.append(el)

        if skipped:
            logger.info("Skipped %d announcement/rules post(s) on %s", skipped, novel_url)
        if not anchors:
            # External-only posts (a bare link to an off-site reader) have no chapter list here.
            logger.warning(
                "No in-site chapters on %s (external or one-shot post); skipped",
                novel_url,
            )
        return anchors

    def parse_chapter_title(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.title = soup.get_text(" ", strip=True)

    # -- chapter -------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        url = self.build_chapter_url(chapter)
        soup = self.scraper.get_soup(url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {url}")
        body = soup.select_one(".entry-content")
        if not body:
            raise LNException(f"No chapter body at {url}")

        for bad in body.select(
            "script, style, ins, iframe, form, .sharedaddy, .jp-relatedposts, "
            ".wpcom-remote-login, .post-navigation"
        ):
            bad.decompose()
        for p in body.find_all("p"):
            if _NAV_LINE_RE.match(p.get_text(" ", strip=True)):
                p.decompose()

        text = body.get_text(" ", strip=True)
        urls = _URL_RE.findall(text)
        prose = _URL_RE.sub("", text).strip(" :-–")
        if (
            urls
            and len(prose) < _OFFSITE_MAX_PROSE
            and not any(u.startswith(self._home) for u in urls)
        ):
            # Off-site only: the text lives elsewhere, so the chapter is skipped like a locked one.
            raise LNException(f"Off-site chapter (link only): {url}")
        chapter.body = self.cleaner.extract_contents(body)
