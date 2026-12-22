"""hannietranslation.wordpress.com (Hannie Translation) — English translations of Chinese web novels.

WordPress.com blog. The homepage and its navigation pages link each novel's
"Table of Contents" post. Each TOC post is a flat numbered list (``01`` ..
``NNN``, no volume groups) of chapter posts under ``/YYYY/MM/DD/<novel-slug>-NN/``.
Chapter text is the post ``.entry-content``; the "TOC | Next" navigation line is
removed.
"""

import logging
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

# Full nav line: pipe-separated Previous/TOC/Next/EPUB items that include TOC. A bare
# "Next." story line has no pipe and is kept.
_NAV_LINE_RE = re.compile(
    r"^\s*(?=.*\b(?:toc|table of contents)\b)"
    r"(?:(?:previous|next|toc|table of contents|epub)\s*\|\s*)+"
    r"(?:previous|next|toc|table of contents|epub)\s*$",
    re.IGNORECASE,
)
_CACHE_TTL = 3600.0
_BARE_TITLE_RE = re.compile(r"\d+(?:\s*(?:\(END\)|♡))?|SS\d+", re.IGNORECASE)
_STATUS_RE = re.compile(r"Status\s*:\s*([A-Za-z]+)", re.IGNORECASE)
_STATUS_MAP = {
    "completed": "Completed",
    "ongoing": "Ongoing",
    "hiatus": "Hiatus",
}


class HannieTranslationCrawler(SoupTemplate):
    base_url = ["https://hannietranslation.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._toc_cache: Optional[Tuple[float, Dict[str, Tuple[str, Optional[str], str]]]] = None

    @staticmethod
    def _is_toc(url: str, content: PageSoup) -> bool:
        pat = re.compile(
            r"/\d{4}/\d{2}/\d{2}/" + re.escape(url.rstrip("/").rsplit("/", 1)[-1]) + r"-"
        )
        return any(pat.search(str(a.get("href") or "")) for a in content.select("a[href]"))

    def _toc_map(self) -> Dict[str, Tuple[str, Optional[str], str]]:
        if self._toc_cache and time.monotonic() - self._toc_cache[0] < _CACHE_TTL:
            return self._toc_cache[1]

        found: Dict[str, List[Any]] = {}
        home = self.scraper.get_soup(self.scraper.origin)
        nav: Dict[str, str] = {}
        for a in home.select("a.wp-block-pages-list__item__link[href]"):
            href = str(a.get("href") or "").split("?")[0]
            if href.startswith(self.scraper.origin) and href.rstrip(
                "/"
            ) != self.scraper.origin.rstrip("/"):
                nav.setdefault(href, a.get_text(separator=" ", strip=True))
        nav_tocs: List[str] = []
        for path, soup in [(self.scraper.origin, home)] + [
            (u, self.scraper.get_soup(u)) for u in nav
        ]:
            content = soup.select_one(".entry-content")
            if not content:
                continue
            if path in nav and self._is_toc(path, content):
                nav_tocs.append(path)
            title, toc = "", None
            blurb: List[str] = []
            for p in content.find_all("p"):
                text = p.get_text(separator=" ", strip=True)
                link = p.find("a", href=True)
                if not text:
                    continue
                if "has-text-align-center" in str(p.get("class") or ""):
                    title, blurb, toc = text, [], None
                elif link and text.lower() == "table of contents":
                    href = str(link.get("href") or "").split("?")[0]
                    if not href.startswith(self.scraper.origin) or re.search(
                        r"/\d{4}/\d{2}/\d{2}/", href
                    ):
                        continue
                    toc = href
                    if href not in found:
                        found[href] = [title, None, "\n".join(blurb)]
                elif _STATUS_RE.match(text):
                    match = _STATUS_RE.match(text)
                    word = match.group(1).lower() if match else ""
                    if toc and found[toc][1] is None:
                        found[toc][1] = _STATUS_MAP.get(word, "Unknown")
                    toc = None
                elif not link:
                    blurb.append(text)

        for href in nav_tocs:
            slug = href.rstrip("/").rsplit("/", 1)[-1]
            if not any(u.rstrip("/").rsplit("/", 1)[-1] == slug for u in found):
                found[href] = [nav[href], None, ""]

        if not found:
            raise LNException("No novels found on the home or navigation pages")
        result: Dict[str, Tuple[str, Optional[str], str]] = {}
        for href, (title, status, synopsis) in found.items():
            if not title:
                slug = href.rstrip("/").rsplit("/", 1)[-1]
                title = " ".join(w.capitalize() for w in slug.split("-") if w)
            result[href] = (title, status if status is not None else "Unknown", synopsis)
        self._toc_cache = (time.monotonic(), result)
        return result

    def _catalog(self) -> List[SearchResult]:
        return [
            SearchResult(title=title, url=url, info=status or "")
            for url, (title, status, _) in self._toc_map().items()
        ]

    def search(self, query: str) -> Iterable[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    def read_novel(self, novel: Novel) -> None:
        toc_url = novel.url.split("?")[0]
        slug = toc_url.rstrip("/").rsplit("/", 1)[-1]
        listed = self._toc_map().get(toc_url)
        listed_title, status, synopsis = listed or ("", "Unknown", "")
        novel.status = status
        novel.synopsis = synopsis
        soup = self.scraper.get_soup(toc_url)

        raw = listed_title
        if not raw:
            og_title = soup.select_one('meta[property="og:title"]')
            raw = str(og_title.get("content") or "").strip() if og_title else ""
            if not raw:
                title_el = soup.select_one("h1.entry-title, h1")
                raw = title_el.text if title_el else ""
            raw = re.sub(r"\s*[–-]?\s*Table of Contents\s*$", "", raw, flags=re.IGNORECASE).strip()
            raw = re.sub(r"\s*[–-]\s*Hannie Translation\s*$", "", raw, flags=re.IGNORECASE).strip()
            if not raw or raw.lower() == "hannie translation":
                raw = " ".join(w.capitalize() for w in slug.split("-") if w)
        novel.title = raw

        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            novel.cover_url = self.absolute_url(str(og.get("content") or ""))

        content = soup.select_one(".entry-content")
        if not content:
            raise LNException(f"No table of contents on {toc_url}")

        chapter_re = re.compile(
            r"/\d{4}/\d{2}/\d{2}/"
            + re.escape(slug)
            + r"-(?:(prologue)|side-story-(\d+)|(?:chapter-)?(\d+)(?:-end)?)/?$"
        )
        seen = set()
        for a in content.select("a[href]"):
            href = str(a.get("href") or "").split("?")[0]
            match = chapter_re.search(href)
            if not match or not href.startswith(self.scraper.origin) or href in seen:
                continue
            seen.add(href)
            prologue, side, num = match.group(1), match.group(2), match.group(3)
            if prologue:
                default = "Prologue"
            elif side:
                default = f"Side Story {int(side)}"
            else:
                default = f"Chapter {int(num)}"
            text = a.get_text(separator=" ", strip=True)
            title = default if not text or _BARE_TITLE_RE.fullmatch(text) else text
            novel.chapters.append(Chapter(id=len(novel.chapters) + 1, url=href, title=title))

        if not novel.chapters:
            logger.warning("No chapters found for %s", toc_url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        body = soup.select_one(".entry-content")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")

        for bad in body.select(
            "script, style, ins, iframe, form, .sharedaddy, .jp-relatedposts, "
            ".wpcom-remote-login, .post-navigation, .wp-block-jetpack-subscriptions"
        ):
            bad.extract()
        for p in body.find_all("p"):
            if _NAV_LINE_RE.match(p.get_text(separator=" ", strip=True)):
                p.extract()

        chapter.body = self.cleaner.extract_contents(body)
