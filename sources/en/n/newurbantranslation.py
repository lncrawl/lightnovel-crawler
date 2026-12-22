"""New Urban Translation: a Blogger blog of web-novel translations.

- Catalog: the full post feed, grouped by the code that opens each chapter title
  ("CODE Chapter 12: ..."); the code is the novel key. The chapter number is
  optional: "CODE Chapter Sixty" is a chapter too.
- Machine translation: a novel whose translator's note in any post carries an MTL
  disclosure is left out of the catalog.
- Title, author, status and synopsis: from the static page that links to the
  novel's posts (its "Title:", "Author:", "Status:" and "Synopsis:" lines). A novel
  with no such page is titled by its code.
- Novel URL: ``<home>search?q=<code>``; chapters: that code's posts, in publish order.
- Body: the "NEXT"/"PREV" links to other posts are removed.
- Paywall: none seen. A body matching ``locked_re`` is refused as locked.
"""

from collections import Counter
from difflib import SequenceMatcher
from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, cast
from urllib.parse import quote, unquote, urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_MAX_PAGES = 80
_PAGE_SIZE = 150  # Blogger's cap per feed request

#: "CODE Chapter 12", "## CODE **Chapter 3**", "\"CODE\" Chapter Sixty"
_CHAPTER_RE = re.compile(
    r"^[\s#*_\"'“”‘’]*([A-Za-z0-9][A-Za-z0-9?]{1,19})[\s#*_:\-–—]*"
    r"(?:chapter|chap\.?|ch\.?|episode)\b[\s*#_:.\-–—]*(\d+(?:\.\d+)?)?",
    re.IGNORECASE,
)
_NOT_A_CODE = {
    "chapter",
    "chap",
    "ch",
    "episode",
    "part",
    "volume",
    "bonus",
    "extra",
}
#: a machine-translation disclosure in the translator's note
_MTL_RE = re.compile(
    r"\bthis is (?:mtl|machine translat\w*)\b"
    r"|\bmachine translation with (?:post-?)?editing\b",
    re.IGNORECASE,
)
_PAGE_LINK_RE = re.compile(r"href=[\"']([^\"']+/\d{4}/\d{2}/[^\"'#?]+\.html)")
#: "Title: ..." / "Author: ..." style lines on a novel's static page
_LABEL_LINE_RE = re.compile(
    r"^\s*(title|authors?|status|synopsis|summary|introduction|genres?|updated|"
    r"last updated|latest|word count)\s*:\s*(.*)$",
    re.IGNORECASE,
)
_CHAPTER_LINE_RE = re.compile(r"^\s*(?:chapter|chap\.?|ch\.?|episode)\b", re.IGNORECASE)
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}
#: navigation links: a permalink whose text is a misspelling of one of these words
_NAV_WORDS = ("next", "previous", "prev", "back", "home")
_NAV_MAX_LEN = 14
_PERMALINK_PATH_RE = re.compile(r"/\d{4}/\d{2}/[^/]+\.html$")


def _alt_link(entry: Dict[str, Any]) -> Optional[str]:
    return next(
        (x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"),
        None,
    )


def _publish(entry: Dict[str, Any]) -> str:
    return cast(str, entry.get("published", {}).get("$t", ""))


def _plain(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html or "")).split())


def _is_nav_link(a: Any) -> bool:
    text = " ".join(a.get_text(" ", strip=True).split()).lower()
    if not text or len(text) > _NAV_MAX_LEN:
        return False
    if not _PERMALINK_PATH_RE.search(urlparse(a.get("href") or "").path):
        return False
    return max(SequenceMatcher(None, text, w).ratio() for w in _NAV_WORDS) >= 0.6


def _page_fields(page: Dict[str, Any], soup: PageSoup) -> Dict[str, Any]:
    """title, author, status, synopsis from a static page's labelled lines."""
    out: Dict[str, Any] = {"title": "", "author": "", "status": "", "synopsis": ""}
    syn: List[str] = []
    after: List[str] = []  # unlabelled lines after the labels, before the chapter list
    in_synopsis = in_block = False
    for raw in soup.get_text("\n", strip=True).split("\n"):
        line = " ".join(raw.split())
        m = _LABEL_LINE_RE.match(line)
        if m:
            label, value = m.group(1).lower(), m.group(2).strip()
            in_synopsis = label in ("synopsis", "summary", "introduction")
            in_block, after = True, []
            if label == "title":
                out["title"] = out["title"] or value
            elif label.startswith("author"):
                out["author"] = out["author"] or value
            elif label == "status":
                out["status"] = out["status"] or value
            elif in_synopsis and value:
                syn.append(value)
            continue
        if _CHAPTER_LINE_RE.match(line):
            in_synopsis = in_block = False
        elif in_synopsis:
            if len(syn) < 40 and line:
                syn.append(line)
        elif in_block and any(ch.isalnum() for ch in line):
            after.append(line)
    # a blurb with no "Synopsis:" label sits between the metadata and the chapters
    if not syn:
        syn = after[:40]
    # the page's own title element is cleaner than the "Title:" line when set
    own = (page.get("title", {}).get("$t", "") or "").strip().strip('"“”').strip()
    out["title"] = own or out["title"].strip('"“”').strip()
    out["synopsis"] = "\n".join(syn)[:3000]
    return out


class NewUrbanTranslationCrawler(SoupTemplate):
    base_url = ["https://newurbantranslation.blogspot.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1
    body_selector = "div.post-body.entry-content, div.post-body, .entry-content"
    locked_re = re.compile(
        r"Get instant access to all chapters|This chapter is locked", re.IGNORECASE
    )

    def initialize(self) -> None:
        self._catalog_cache: Optional[List[Dict[str, Any]]] = None

    # -- catalog ------------------------------------------------------- #

    def _feed(self, path: str) -> List[Dict[str, Any]]:
        """Every entry of a Blogger feed, paged by ``start-index``."""
        entries: List[Dict[str, Any]] = []
        start = 1
        total = 0
        for _ in range(_MAX_PAGES):
            data = self.scraper.get_json(
                f"{self.scraper.origin}{path}&max-results={_PAGE_SIZE}&start-index={start}"
            )
            feed = data.get("feed", {})
            batch = feed.get("entry") or []
            entries.extend(batch)
            total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            start += len(batch)
            if not batch or start > total:
                break
        else:
            raise LNException(f"Feed {path} exceeds {_MAX_PAGES} pages")
        if total and len(entries) < total:
            raise LNException(f"Feed {path} incomplete: {len(entries)} of {total} entries")
        return entries

    def _page_meta(self, path_key: Dict[str, str]) -> Dict[str, Dict[str, Any]]:
        """{code: static-page fields}; a page belongs to the code its links point to."""
        meta: Dict[str, Dict[str, Any]] = {}
        for page in self._feed("feeds/pages/default?alt=json"):
            html = page.get("content", {}).get("$t", "") or ""
            found = Counter(
                path_key[urlparse(link).path]
                for link in _PAGE_LINK_RE.findall(html)
                if urlparse(link).path in path_key
            )
            if not found:
                continue
            code = found.most_common(1)[0][0]
            if code not in meta:
                meta[code] = _page_fields(page, self.scraper.make_soup(html))
        return meta

    def _build_catalog(self) -> List[Dict[str, Any]]:
        groups: Dict[str, Dict[str, Any]] = {}
        path_key: Dict[str, str] = {}
        for e in self._feed("feeds/posts/default?alt=json"):
            title = (e.get("title", {}).get("$t", "") or "").strip()
            link = _alt_link(e)
            m = _CHAPTER_RE.match(title)
            if not link or not m or m.group(1).lower() in _NOT_A_CODE:
                continue
            key = m.group(1).upper()
            g = groups.setdefault(key, {"key": key, "posts": [], "mtl": False})
            g["posts"].append({"t": title, "u": link, "n": m.group(2), "p": _publish(e)})
            path_key[urlparse(link).path] = key
            if not g["mtl"] and _MTL_RE.search(_plain(e.get("content", {}).get("$t", ""))):
                g["mtl"] = True

        meta = self._page_meta(path_key)
        novels: List[Dict[str, Any]] = []
        for key, g in groups.items():
            if g["mtl"]:
                logger.info("Left out machine-translated novel %s", key)
                continue
            info = meta.get(key, {})
            novels.append(
                {
                    "key": key,
                    "title": info.get("title") or key,
                    "author": info.get("author", ""),
                    "status": info.get("status", ""),
                    "synopsis": info.get("synopsis", ""),
                    "posts": g["posts"],
                }
            )
        novels.sort(key=lambda n: (-len(n["posts"]), n["key"]))
        logger.info("Catalog: %d novels, %d with a static page", len(novels), len(meta))
        return novels

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _novel_url(self, key: str) -> str:
        return f"{self.scraper.origin}search?q={quote(key, safe='')}"

    def search(self, query: str) -> List[SearchResult]:
        words = (query or "").lower().split()
        results: List[SearchResult] = []
        for n in self._catalog():
            text = f"{n['key']} {n['title']}".lower()
            if all(w in text for w in words):
                results.append(SearchResult(title=n["title"], url=self._novel_url(n["key"])))
        return results[:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        m = re.search(r"[?&]q=([^&#]+)", novel.url)
        if not m:
            raise LNException(f"Expected a search?q=<code> URL: {novel.url}")
        key = unquote(m.group(1)).upper()
        info = next((n for n in self._catalog() if n["key"] == key), None)
        if info is None:
            raise LNException(f"No novel for code {key}")
        novel.title = info["title"]
        novel.author = info["author"]
        novel.synopsis = info["synopsis"]
        novel.status = _STATUS.get(info["status"].lower(), NovelStatus.unknown.value)

        posts = sorted(info["posts"], key=lambda p: (p["p"], float(p["n"] or 0)))
        seen = set()
        for p in posts:
            if p["u"] in seen:
                continue
            seen.add(p["u"])
            heading = re.sub(
                rf"^[\s#*_]*{re.escape(key)}[\s#*_:\-–—]*",
                "",
                p["t"],
                flags=re.IGNORECASE,
            ).strip(" *#_")
            heading = re.sub(r"\s+", " ", heading) or (
                f"Chapter {float(p['n']):g}" if p["n"] else p["t"]
            )
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                title=heading,
                url=p["u"],
                volume=1,
            )
        if not novel.chapters:
            raise LNException(f"No chapter posts for code {key}")
        novel.add_volume(id=1)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        for a in body.select("a"):
            if _is_nav_link(a):
                a.decompose()
        for el in body.select("p, div, span, h1, h2, h3, h4"):
            if not el.get_text(strip=True) and not el.find(["img", "iframe"]):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
