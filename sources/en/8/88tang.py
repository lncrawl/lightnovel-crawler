import logging
import re
import time
from typing import Dict, Iterable, Optional, Tuple
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_MAX_SEARCH_PAGES = 4
_CHAPTER_RE = re.compile(r"-chapter-(\d+)(-part-\d+)?/?$")
_TOC_SLUG_RE = re.compile(r"-table-of-contents?$")
# Headings read "Title by Author ~Table of\xa0Content~"; date-only anchors appear on search pages.
_TOC_SUFFIX = re.compile(r"[\s~–\-]*Table\s+of\s+Contents?[\s~–\-]*$", re.IGNORECASE)
_DATE_RE = re.compile(r"\d{1,2} \w+ \d{4}(\s+\d{1,2} \w+ \d{4})?")
# Heading split at the word "by", with or without a space before it ("《Title》by Author").
_BY_RE = re.compile(r"\s*\bby\b")
_CACHE_TTL = 3600.0
_toc_cache: Dict[str, Tuple[float, Dict[str, str]]] = {}


def _split_title(raw: str) -> Tuple[str, str]:
    """(title, author) from a heading "Title by Author"; author is "" when there is no "by"."""
    parts = _BY_RE.split(raw, 1)
    title = parts[0].strip().rstrip(" –-").strip()
    author = parts[1].strip() if len(parts) > 1 else ""
    return title, author


class TangEatDrinkRead(Crawler):
    base_url = "https://88tangeatdrinkread.wordpress.com/"
    language = "en"
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _tocs_in(self, soup: PageSoup, found: Dict[str, str]) -> int:
        """Add the TOC posts linked from a search page to ``found``; return how many were new."""
        before = len(found)
        home = self._home()
        # Results sit in <article>; sidebar and footer links list every TOC.
        for a in soup.select("article a[href]"):
            href = str(a.get("href") or "").split("?")[0]
            if not href.startswith(home) or "table-of-content" not in href:
                continue
            if href in found:
                continue
            text = _TOC_SUFFIX.sub("", a.get_text(" ", strip=True)).strip()
            if text and not _DATE_RE.fullmatch(text):
                found[href] = text
        return len(found) - before

    def _toc_map(self) -> Dict[str, str]:
        """Map each novel TOC URL to a title, read from the site search pages."""
        home = self._home()
        hit = _toc_cache.get(home)
        if hit and time.monotonic() - hit[0] < _CACHE_TTL:
            return hit[1]

        found: Dict[str, str] = {}
        for page in range(1, _MAX_SEARCH_PAGES + 1):
            path = "" if page == 1 else f"page/{page}/"
            soup = self.scraper.get_soup(f"{home}{path}?s=table+of+content")
            if not self._tocs_in(soup, found):
                break

        if not found:
            raise LNException("No TOC posts found in the site search")
        _toc_cache[home] = (time.monotonic(), found)
        return found

    def search(self, query: str) -> Iterable[SearchResult]:
        query = query.strip()
        if not query:
            return []
        home = self._home()
        # The site search matches the TOC posts by title, author and Chinese title.
        soup = self.scraper.get_soup(f"{home}?s=table+of+content+{quote_plus(query)}")
        found: Dict[str, str] = {}
        self._tocs_in(soup, found)
        return [SearchResult(title=_split_title(t)[0], url=u) for u, t in list(found.items())[:50]]

    def read_novel(self, novel: Novel) -> None:
        toc_url = novel.url.split("?")[0]
        # The TOC post has no status field.
        novel.status = NovelStatus.unknown.value
        soup = self.scraper.get_soup(toc_url)

        title_el = soup.select_one("h1.entry-title, h1")
        raw = title_el.get_text(" ", strip=True) if title_el else ""
        raw = _TOC_SUFFIX.sub("", raw).strip()
        if not raw:
            raise LNException(f"No title on {toc_url}")
        novel.title, author = _split_title(raw)
        if author:
            novel.author = author

        # No cover: og:image is the site's paper-journal logo on every post.

        content = soup.select_one(".entry-content")
        if not content:
            raise LNException(f"No table of contents on {toc_url}")

        home = self._home()
        by_number: Dict[int, Tuple[bool, str]] = {}
        for a in content.select("a[href]"):
            href = str(a.get("href") or "").split("?")[0]
            if not href.startswith(home):
                continue
            m = _CHAPTER_RE.search(href)
            if not m:
                continue
            num, part = int(m.group(1)), bool(m.group(2))
            if num not in by_number or (by_number[num][0] and not part):
                by_number[num] = (part, href)

        for num in sorted(by_number):
            novel.add_chapter(
                url=by_number[num][1],
                title=f"Chapter {num}",
            )

        syn = self._synopsis_link(soup, content, toc_url)
        if syn:
            novel.synopsis = self._synopsis(syn)

        if not novel.chapters:
            logger.warning("No chapters found for %s", toc_url)

    def _synopsis_link(self, soup: PageSoup, content: PageSoup, toc_url: str) -> Optional[str]:
        """The novel's synopsis post.

        In the TOC body it is the first link after a "Synopsis" heading paragraph. Otherwise it is a
        site-menu "Synopsis" link whose slug is this TOC's slug, with or without "-synopsis".
        """
        home = self._home()

        def other_post(href: str) -> bool:
            return bool(href) and href.startswith(home) and href != toc_url

        elements = content.find_all(True)
        for index, el in enumerate(elements):
            if el.name == "p" and el.get_text(" ", strip=True) == "Synopsis":
                for nxt in elements[index + 1 :]:
                    if nxt.name == "a" and nxt.get("href"):
                        href = str(nxt.get("href")).split("?")[0]
                        if other_post(href):
                            return href
                break

        stem = _TOC_SLUG_RE.sub("", toc_url.rstrip("/").rsplit("/", 1)[-1])
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "").split("?")[0]
            if (
                other_post(href)
                and a.get_text(" ", strip=True) == "Synopsis"
                and href.rstrip("/").rsplit("/", 1)[-1] in (stem, stem + "-synopsis")
            ):
                return href
        return None

    def _synopsis(self, url: str) -> str:
        """The novel's own "synopsis" post: its paragraphs, one per line."""
        body = self.scraper.get_soup(url).select_one(".entry-content")
        if not body:
            raise LNException(f"No synopsis body at {url}")
        if any(
            _CHAPTER_RE.search(str(a.get("href") or "").split("?")[0])
            for a in body.select("a[href]")
        ):
            return ""  # a chapter list under another slug, not a synopsis
        for bad in body.select(".sharedaddy, .jp-relatedposts, script, style"):
            bad.extract()
        paras = [p.get_text(" ", strip=True) for p in body.find_all("p")]
        return "\n".join(t for t in paras if t)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        body = soup.select_one(".entry-content")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")

        for bad in body.select(
            "script, style, ins, iframe, form, .sharedaddy, .jp-relatedposts, "
            ".wpcom-remote-login, .post-navigation"
        ):
            bad.extract()
        for p in body.find_all("p"):
            text = p.get_text(" ", strip=True)
            if len(text) < 80 and p.find("a", href=re.compile(r"table-of-content")):
                p.extract()

        chapter.body = self.cleaner.extract_contents(body)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
