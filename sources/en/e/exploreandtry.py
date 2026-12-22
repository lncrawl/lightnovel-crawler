"""exploreandtry.blogspot.com (Explore and Try): English translations of Chinese novels, Blogger.

The blog has no labels. Novels are listed on the translation index page
(``/p/novel-translation.html``): each novel has a static page ``/p/<slug>.html``
with metadata, a synopsis before the chapter list, and links to its chapter
posts (dated ``/YYYY/MM/<slug>.html`` posts). Chapters are ordered by the
chapter number in their slug when every link has one, else in page order.
"""

import logging
import re
from typing import Iterable, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOST_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?exploreandtry\.blogspot\.(?:com|ie)", re.IGNORECASE
)
_INDEX_PATH = "p/novel-translation.html"
_NOVEL_PAGE_RE = re.compile(r"^/p/([^/]+)\.html$")
_CHAPTER_RE = re.compile(r"^/\d{4}/\d{2}/([^/]+)\.html$")
_NUM_RE = re.compile(r"-(\d+)$")
_MAX_CHAPTERS = 2000
_FEED_MAX_PAGES = 20
_SYNOPSIS_MAX_LEN = 4000
_FOOTER_RE = re.compile(
    r"dark mode|previous chapter|next chapter|table of content|^\s*(previous|next|synopsis)\s*$"
    r"|become a patron|feed maggie|^links:?$|patreon|support (me|us)|buy me a coffee|quiz"
    r"|^[\s\-–—=*_~|.•]*$",
    re.IGNORECASE,
)
_FOOTER_MAX_LEN = 160
_CHAPTER_LINE_RE = re.compile(r"^(chapter\s*\d+|ch\.?\s*\d+|read here!?)\b", re.IGNORECASE)
_FIELD_RE = re.compile(
    r"^(Name|Author|Raw Status|Status|Label|Translator|Genre|Tags?)\s*[:：]\s*(.*)$",
    re.IGNORECASE,
)
_STATUS = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "complete": "Completed",
    "hiatus": "Hiatus",
    "dropped": "Cancelled",
}


def _norm(url: str, base: str) -> Optional[str]:
    absu = urljoin(base, url or "")
    if not _HOST_RE.match(absu):
        return None
    p = urlparse(absu)
    return f"https://exploreandtry.blogspot.com{p.path}"


def _chapter_path(url: str) -> Optional[str]:
    m = _CHAPTER_RE.match(urlparse(url).path)
    return m.group(1) if m else None


class ExploreAndTryCrawler(SoupTemplate):
    base_url = ["https://exploreandtry.blogspot.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._novels: Optional[List[Tuple[str, str]]] = None

    def _catalog(self) -> List[Tuple[str, str]]:
        if self._novels is not None:
            return self._novels
        origin = self.scraper.origin
        index = self.scraper.get_soup(f"{origin}{_INDEX_PATH}")
        body = index.select_one("div.post-body") or index
        seen = set()
        candidates: List[str] = []
        for a in body.select("a[href]"):
            url = _norm(str(a.get("href") or ""), origin)
            if not url or url in seen:
                continue
            if not _NOVEL_PAGE_RE.match(urlparse(url).path):
                continue
            seen.add(url)
            candidates.append(url)
        novels: List[Tuple[str, str]] = []
        for url in candidates:
            try:
                soup = self.scraper.get_soup(url)
            except Exception as e:
                logger.warning("Skipped %s: %s", url, e)
                continue
            if not self._chapter_links(soup, url):
                continue
            novels.append((self._page_title(soup, url), url))
        self._novels = novels
        return novels

    @staticmethod
    def _page_title(soup: PageSoup, url: str) -> str:
        h = soup.select_one("h3.post-title, h1.post-title, h2.post-title, .post-title")
        if h:
            t = re.sub(r"\s+", " ", h.get_text(separator=" ", strip=True)).strip()
            if t:
                return t
        m = _NOVEL_PAGE_RE.match(urlparse(url).path)
        slug = m.group(1) if m else ""
        return slug.replace("-", " ").title()

    def _chapter_links(self, soup: PageSoup, page_url: str) -> List[Tuple[str, str]]:
        body = soup.select_one("div.post-body") or soup
        links: List[Tuple[str, str]] = []
        seen = set()
        for a in body.select("a[href]"):
            url = _norm(str(a.get("href") or ""), page_url)
            if not url or url in seen or _chapter_path(url) is None:
                continue
            seen.add(url)
            title = re.sub(r"\s+", " ", a.get_text(separator=" ", strip=True)).strip()
            links.append((title, url))
        nums = [_NUM_RE.search(str(_chapter_path(u) or "")) for _, u in links]
        if links and all(nums):

            def sort_key(item: Tuple[str, str]) -> int:
                m = _NUM_RE.search(str(_chapter_path(item[1]) or ""))
                return int(m.group(1)) if m else 0

            links.sort(key=sort_key)
        return links[:_MAX_CHAPTERS]

    def search(self, query: str) -> Iterable[SearchResult]:
        words = query.lower().split()
        results: List[SearchResult] = []
        for title, url in self._catalog():
            if all(w in title.lower() for w in words):
                results.append(SearchResult(title=title, url=url))
        return results[:50]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        novel.title = self._page_title(soup, novel.url)
        self._read_fields(soup, novel)
        links = self._chapter_links(soup, novel.url)
        if not links:
            raise LNException(f"No chapter posts linked from {novel.url}")
        if len(links) == 1:
            links, broke = self._follow_next(links[0][1])
            if broke and links:
                links += self._feed_tail(links[-1][1])
        novel.chapters = [
            Chapter(id=i, title=title or f"Chapter {i}", url=url, volume=1)
            for i, (title, url) in enumerate(links, 1)
        ]
        novel.volumes = [Volume(id=1)]

    def _follow_next(self, first_url: str) -> Tuple[List[Tuple[str, str]], bool]:
        out: List[Tuple[str, str]] = []
        seen = set()
        url: Optional[str] = first_url
        while url and url not in seen and len(out) < _MAX_CHAPTERS:
            seen.add(url)
            try:
                soup = self.scraper.get_soup(url)
            except Exception as e:
                if not out:
                    raise
                logger.warning("Chapter chain stops at %s: %s", url, e)
                return out, True
            title_el = soup.select_one("h3.post-title, h1.post-title, .post-title")
            title = (
                re.sub(r"\s+", " ", title_el.get_text(separator=" ", strip=True)).strip()
                if title_el
                else ""
            )
            out.append((title, url))
            nxt = None
            for a in (soup.select_one("div.post-body") or soup).select("a[href]"):
                if re.fullmatch(r"\s*next\s*", a.text, re.IGNORECASE):
                    cand = _norm(str(a.get("href") or ""), url)
                    if cand and _chapter_path(cand) is not None:
                        nxt = cand
                        break
            url = nxt
        return out, False

    def _feed_tail(self, last_url: str) -> List[Tuple[str, str]]:
        m = re.match(r"^(.*-)(\d+)$", _chapter_path(last_url) or "")
        if not m:
            return []
        pat = re.compile(r"^" + re.escape(m.group(1)) + r"(\d+)$")
        last_no = int(m.group(2))
        found: dict = {}
        start = 1
        for _ in range(_FEED_MAX_PAGES):
            data = self.scraper.get_json(
                f"{self.scraper.origin}feeds/posts/summary?alt=json"
                f"&max-results=150&start-index={start}"
            )
            entries = (data.get("feed", {}) or {}).get("entry") or []
            for e in entries:
                href = next(
                    (x["href"] for x in e.get("link", []) if x.get("rel") == "alternate"),
                    "",
                )
                url = _norm(href, self.scraper.origin) if href else None
                mm = pat.match(_chapter_path(url) or "") if url else None
                if url and mm and int(mm.group(1)) > last_no:
                    title = re.sub(r"\s+", " ", e.get("title", {}).get("$t", "")).strip()
                    found[int(mm.group(1))] = (title, url)
            if not entries:
                break
            start += len(entries)
        if found:
            logger.info(
                "Chain broke at %s: %d later post(s) from the feed",
                last_url,
                len(found),
            )
        return [found[k] for k in sorted(found)]

    def _read_fields(self, soup: PageSoup, novel: Novel) -> None:
        body = soup.select_one("div.post-body")
        if not body:
            return
        for img in body.select("img"):
            src = str(img.get("src") or "")
            if src and "88x31" not in src:
                novel.cover_url = self.absolute_url(src)
                break
        fields: dict = {}
        synopsis: List[str] = []
        for ln in [
            x.strip() for x in body.get_text(separator="\n", strip=True).split("\n") if x.strip()
        ]:
            if _CHAPTER_LINE_RE.match(ln):
                break
            m = _FIELD_RE.match(ln)
            if m:
                fields.setdefault(m.group(1).lower(), m.group(2).strip())
                continue
            if not _FOOTER_RE.search(ln) and len(ln) <= 2000:
                synopsis.append(ln)
        author = fields.get("author", "")
        if author:
            novel.author = author
        name = fields.get("name", "")
        if name and name != novel.title:
            novel.alternative_titles = [name]
        raw = fields.get("raw status") or fields.get("status") or ""
        word = re.split(r"[\s(]+", raw.lower().strip(), maxsplit=1)[0] if raw else ""
        novel.status = _STATUS.get(word, "Unknown")
        tags = fields.get("tags") or fields.get("tag") or fields.get("genre") or ""
        if tags:
            novel.tags = [t.strip() for t in re.split(r"[,/]", tags) if t.strip()]
        novel.synopsis = "\n".join(synopsis)[:_SYNOPSIS_MAX_LEN].strip()

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("div.post-body")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        for el in list(body.find_all(["p", "div", "span", "a"])):
            text = el.get_text(separator=" ", strip=True)
            if (
                len(text) <= _FOOTER_MAX_LEN
                and _FOOTER_RE.search(text)
                and (el.name != "div" or not el.find(["p", "div"]))
            ):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
