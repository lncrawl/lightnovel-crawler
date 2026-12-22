"""awanderingpotato.com (A Wandering Potato) - English translations of Chinese web novels.

Not a WordPress category site: categories are genres, so ``WPCategoryTemplate``
does not fit. Novels are listed on the genre pages linked from the site menu (discovered
from the home page, kept when grouped under status headings). Each novel page lists its
chapters as dated WordPress posts (``/YYYY/MM/DD/slug/``); bodies are read from
those post pages. Novels hosted elsewhere (external links) are not listed.

No lock: the REST API reports ``content.protected`` false for all 5422 posts.
No MTL markers on the site (no "machine translation" claim; human-style English).
"""

from collections import Counter
from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_HEADINGS = {"ongoing", "completed", "on hold", "teaser", "dropped"}
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "on hold": NovelStatus.hiatus.value,
    "dropped": NovelStatus.cancelled.value,
}
_LABEL_RE = re.compile(
    r"^(title|author|作者|translator|status|chapters?|synopsis)\s*[:：]", re.IGNORECASE
)
_NAV_RE = re.compile(r"\bTOC\b|Novelupdates|^CH\d", re.IGNORECASE)
# Chapter slug: <prefix>-ch-<n>, <prefix>-ch-<n>-<part> or <prefix>-<n>-<part> (part 1 of 82 = 82.1).
# Safety cap on REST search pages (100 posts each) per novel; hitting it is logged.
_REST_MAX_PAGES = 50
_CH_RE = re.compile(r"^(.+?)-(?:ch(?:apter)?-?)?(\d+)(?:-(\d+))?$", re.IGNORECASE)


def _text(tag: PageSoup) -> str:
    return " ".join(tag.get_text(" ", strip=True).split()) if tag else ""


def _chapter_key(slug: str) -> Optional[Tuple[int, int]]:
    """(chapter, part) of a chapter slug, None when the slug has no chapter number."""
    m = _CH_RE.match(slug)
    return (int(m.group(2)), int(m.group(3) or 0)) if m else None


def _date(url: str) -> str:
    """Publish date (YYYY/MM/DD) from the post URL: the tie-breaker for chapter order."""
    return "/".join(url.split("/")[3:6])


class AwanderingPotatoCrawler(CrawlerTemplate):
    base_url = ["https://awanderingpotato.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def initialize(self) -> None:
        self._novels: Optional[List[Dict[str, Any]]] = None

    @property
    def api(self) -> str:
        return f"{self._home}wp-json/wp/v2/"

    def _post_re(self) -> re.Pattern[str]:
        return re.compile(r"^https://awanderingpotato\.com/\d{4}/\d{2}/\d{2}/[^/]+/$")

    def _genre_pages(self) -> List[Tuple[str, str]]:
        """(url, label) of the site-menu pages: one-segment paths linked from the nav."""
        out: List[Tuple[str, str]] = []
        for a in self.scraper.get_soup(self._home).select("nav a[href], header a[href]"):
            url = str(a["href"]).split("#")[0].split("?")[0]
            if not url.startswith(self._home):
                continue
            path = url[len(self._home) :].strip("/")
            label = _text(a)
            if (
                path
                and "/" not in path
                and label
                and url.rstrip("/") + "/" not in [u for u, _ in out]
            ):
                out.append((url.rstrip("/") + "/", label))
        return out

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._novels is None:
            seen: Dict[str, Dict[str, Any]] = {}
            for genre, label in self._genre_pages():
                ec = self.scraper.get_soup(genre).select_one(".entry-content")
                if not ec:
                    continue
                # A genre list is grouped under status headings; other menu pages
                # (novel pages, policy pages) have none and are not catalogue pages.
                if not any(_text(p).lower() in _HEADINGS for p in ec.find_all("p")):
                    continue
                status = ""
                for p in ec.find_all("p"):
                    text = _text(p)
                    if text.lower() in _HEADINGS:
                        status = text
                        continue
                    if re.match(r"^(Chapter|Arc)\b", text) or "|" in text:
                        continue  # chapter rows of a novel page, not catalog entries
                    for a in p.select("a[href]"):
                        url = str(a["href"]).split("#")[0]
                        if url.startswith(self._home) and url not in seen and _text(a):
                            seen[url] = {
                                "url": url,
                                "title": _text(a),
                                "status": status,
                                "genre": label,
                            }
            if not seen:
                raise LNException("No novel lists found in the site menu")
            self._novels = list(seen.values())
        return self._novels

    def _result(self, n: Dict[str, Any]) -> SearchResult:
        return SearchResult(title=n["title"], url=n["url"], info=n["status"] or n["genre"])

    def search(self, query: str) -> List[SearchResult]:
        q = query.strip().lower()
        return [self._result(n) for n in self._catalog() if q in n["title"].lower()][:50]

    def read_novel(self, novel: Novel) -> None:
        try:
            soup = self.scraper.get_soup(novel.url)
        except Exception as e:
            # The genre pages still list some novels whose page was removed (404).
            if getattr(getattr(e, "response", None), "status_code", None) == 404:
                raise LNException(
                    f"Novel page not found (HTTP 404), the catalogue entry is stale: {novel.url}"
                ) from e
            raise
        ec = soup.select_one(".entry-content")
        if not ec:
            raise LNException(f"No novel content at {novel.url}")
        listed = next((n for n in self._catalog() if n["url"] == novel.url), {})
        novel.title = _text(soup.select_one("h1")) or listed.get("title", "")
        novel.tags = [listed["genre"]] if listed.get("genre") else []
        status = listed.get("status", "").lower()
        novel.status = _STATUS.get(status, NovelStatus.unknown.value)

        img = next(
            (i for i in ec.select("img") if not re.search(r"kofi|button", str(i.get("src") or ""))),
            None,
        )
        if img:
            novel.cover_url = image_url(self, img, page_url=novel.url)

        synopsis: List[str] = []
        for p in ec.find_all("p"):
            t = _text(p)
            if p.select_one("a[href]") or re.match(r"^(TOC|CH\d)", t):
                break
            m = re.match(r"^(author|作者)\s*[:：]\s*(.+)$", t, re.IGNORECASE)
            if m:
                novel.author = m.group(2).strip()
                continue
            m = re.match(r"^status\s*[:：]\s*(\w+)", t, re.IGNORECASE)
            if m and m.group(1).lower() in _STATUS:
                novel.status = _STATUS[m.group(1).lower()]
                continue
            if _LABEL_RE.match(t) or len(t) <= 2:
                continue
            synopsis.append(t)
        novel.synopsis = "\n".join(synopsis)

        # The novel page only lists some chapters (often 4 of 56), so the REST
        # posts that share the chapter slug prefix are added as well.
        found: Dict[str, Tuple[str, Optional[Tuple[int, int]]]] = {}
        post_re = self._post_re()
        prefixes: Counter[str] = Counter()
        for a in ec.select("a[href]"):
            url = str(a["href"]).split("#")[0]
            if not post_re.match(url) or url == novel.url:
                continue
            slug = url.rstrip("/").split("/")[-1]
            m = _CH_RE.match(slug)
            if m:
                prefixes[m.group(1)] += 1
            found.setdefault(url, (_text(a) or slug, _chapter_key(slug)))
        if prefixes:
            for url, title in self._rest_chapters(prefixes.most_common(1)[0][0]).items():
                found.setdefault(url, (title, _chapter_key(url.rstrip("/").split("/")[-1])))
        # Numbered chapters by (chapter, part); unnumbered posts last, by publish date.
        ordered = sorted(
            found.items(),
            key=lambda kv: (kv[1][1] is None, kv[1][1] or (0, 0), _date(kv[0])),
        )
        novel.add_volume(id=1)
        for url, (title, _) in ordered:
            novel.add_chapter(id=len(novel.chapters) + 1, title=title, url=url, volume=1)

    def _rest_chapters(self, prefix: str) -> Dict[str, str]:
        out: Dict[str, str] = {}
        term = quote_plus(prefix.replace("-", " "))
        for page in range(1, _REST_MAX_PAGES + 1):
            data = self.scraper.get_json(
                f"{self.api}posts?search={term}&per_page=100&page={page}&_fields=link,title"
            )
            if not isinstance(data, list) or not data:
                break
            for p in data:
                slug = p["link"].rstrip("/").split("/")[-1]
                m = _CH_RE.match(slug)
                if m and m.group(1) == prefix:
                    out[p["link"]] = unescape(p["title"]["rendered"]).strip()
            # A search page can hold only other novels' posts while later pages
            # still hold this one's, so paging stops only at the last page.
            if len(data) < 100:
                break
        else:
            logger.warning("Stopped at %d REST pages for %r", _REST_MAX_PAGES, prefix)
        return out

    def download_chapter(self, chapter: Chapter) -> None:
        ec = self.scraper.get_soup(chapter.url).select_one(".entry-content")
        if not ec:
            raise LNException(f"No content at {chapter.url}")
        for el in ec.select("script, style, .code-block"):
            el.decompose()
        for p in ec.find_all("p"):
            t = _text(p)
            if (len(t) < 120 and _NAV_RE.search(t)) or p.select_one("img[src*=kofi]"):
                p.decompose()
        chapter.body = self.cleaner.extract_contents(ec)
