"""Sweet Dreams Translations: a Blogger blog of Korean web-novel translations.

- Catalog: the full post feed, read once per crawler instance and kept in memory;
  search reads it. Most posts have a blank title, so each chapter post is identified by its body breadcrumb
  ("Home / <Novel title> / ch 12"); the novel key is that title. The last breadcrumb
  segment is a chapter number ("ch 12", "c h 12"), "Side Story N", "Special Side
  Story N", "Prologue" or "Epilogue". Posts without a breadcrumb are not chapters.
- Synopsis: the body of the novel's "Plot Summary" post, found by title (the text
  before any "(Korean title)").
- Title: the breadcrumb title. Chapter title: the post title when it is set, else
  the breadcrumb segment ("Chapter 12", "Side Story 1", "Epilogue").
- Novel URL: ``<home>search?q=<slug>``. Chapters, in order: prologue, numbered
  chapters, side stories, epilogue.
- Body: the translator's notes are kept; the breadcrumb and the Back/Next links are
  removed.
- Machine translation: none seen. Paywall: none seen; a body matching ``locked_re``
  is refused as locked.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Iterable, cast
from urllib.parse import quote, unquote

from slugify import slugify

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_MAX_PAGES = 60
_PAGE_SIZE = 150  # Blogger's cap per feed request

#: the last breadcrumb segment, in the three forms the posts use
_SEG = (
    r"(?P<side>(?:special\s+)?side\s+story)(?:\s+ch(?:apter)?\.?)?\s*(?P<sn>\d+(?:\.\d+)?)\b"
    r"|c\s*h(?:apter)?\.?\s*(?P<cn>\d+(?:\.\d+)?)\b"
    r"|(?P<fixed>prologue|epilogue)\b"
)
#: body breadcrumb: "Home / <Novel title> / ch 12"
_CRUMB_RE = re.compile(r"^\s*Home\s*/\s*(.+?)\s*/\s*(?:" + _SEG + r")", re.IGNORECASE)
#: a breadcrumb line without its "Home" link: "/ <Title> / ch 8"
_CRUMB_LINE_RE = re.compile(r"^\s*(?:home\s*)?/?\s*.*?\s*/\s*(?:" + _SEG + r")\s*$", re.IGNORECASE)
#: the synopsis post's body starts with this label
_SUMMARY_RE = re.compile(r"plot summary\s*:\s*", re.IGNORECASE)
#: the synopsis runs on into a genre line and a chapter list: cut there
_SYNOPSIS_END_RE = re.compile(r"\s-{3,}|\bGenre:|\bChapter's:", re.IGNORECASE)
#: navigation paragraphs at the top or bottom of a body
_NAV_RE = re.compile(
    r"^\s*(?:chapter\s*\d+|back|next|previous|prev|back\s*[/|]\s*next|previous\s*[/|]\s*next)\s*$",
    re.IGNORECASE,
)
#: navigation links
_NAV_LINK_RE = re.compile(r"home|back|next|previous|prev", re.IGNORECASE)


def _alt_link(entry: dict[str, Any]) -> str | None:
    return next(
        (x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"),
        None,
    )


def _publish(entry: dict[str, Any]) -> str:
    return cast(str, entry.get("published", {}).get("$t", ""))


def _plain(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html or "")).split())


def _norm(title: str) -> str:
    """Key for matching a novel to its Plot Summary post: the title before any "(...)"."""
    return slugify(re.sub(r"\(.*", "", title))


def _segment(m: Any) -> tuple[int, float, str]:
    """(order rank, number, label) of a breadcrumb's last segment."""
    if m.group("side"):
        n = float(m.group("sn"))
        return 2, n, f"{' '.join(m.group('side').split()).title()} {n:g}"
    if m.group("cn"):
        n = float(m.group("cn"))
        return 1, n, f"Chapter {n:g}"
    word = m.group("fixed").lower()
    return (0 if word == "prologue" else 3), 0.0, word.title()


class SweetDreamsTranslationsCrawler(CrawlerTemplate):
    can_search = True
    base_url = ["https://sweetdreamstranslations.blogspot.com/"]
    language = "en"
    body_selector = "div.post-body.entry-content, div.post-body, .entry-content"
    locked_re = re.compile(
        r"Get instant access to all chapters|This chapter is locked", re.IGNORECASE
    )

    # -- catalog ------------------------------------------------------- #

    def _entries(self) -> list[dict[str, Any]]:
        """Every post with its body (full-content feed), paged by ``start-index``."""
        entries: list[dict[str, Any]] = []
        start = 1
        for _ in range(_MAX_PAGES):
            data = self.scraper.get_json(
                f"{self.base_url[0]}feeds/posts/default?alt=json"
                f"&max-results={_PAGE_SIZE}&start-index={start}"
            )
            feed = data.get("feed", {})
            batch = feed.get("entry") or []
            entries.extend(batch)
            total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            start += len(batch)
            if not batch or start > total:
                break
        else:
            raise LNException(f"Post feed exceeds {_MAX_PAGES} pages")
        if total and len(entries) < total:
            raise LNException(f"Post feed incomplete: {len(entries)} of {total} posts")
        return entries

    def _build_catalog(self) -> list[dict[str, Any]]:
        groups: dict[str, dict[str, Any]] = {}
        synopsis: dict[str, str] = {}
        for e in self._entries():
            link = _alt_link(e)
            if not link:
                continue
            text = _plain(e.get("content", {}).get("$t", ""))
            crumb = _CRUMB_RE.search(text[:300])
            if not crumb:
                m = _SUMMARY_RE.match(text)
                if m:
                    synopsis.setdefault(
                        _norm(e.get("title", {}).get("$t", "") or ""),
                        _SYNOPSIS_END_RE.split(text[m.end() :], maxsplit=1)[0].strip()[:3000],
                    )
                continue
            title = " ".join(crumb.group(1).split())
            key = slugify(title)
            if not key:
                continue
            rank, number, label = _segment(crumb)
            g = groups.setdefault(key, {"key": key, "title": title, "posts": []})
            g["posts"].append(
                {
                    "r": rank,
                    "n": number,
                    "p": _publish(e),
                    "l": label,
                    "u": link,
                    "t": (e.get("title", {}).get("$t", "") or "").strip(),
                }
            )
        novels = [
            {
                "key": g["key"],
                "title": g["title"],
                "synopsis": synopsis.get(_norm(g["title"]), ""),
                "posts": g["posts"],
            }
            for g in groups.values()
        ]
        novels.sort(key=lambda n: (-len(n["posts"]), n["key"]))
        logger.info(
            "Catalog: %d novels, %d chapter posts, %d with a synopsis",
            len(novels),
            sum(len(n["posts"]) for n in novels),
            sum(1 for n in novels if n["synopsis"]),
        )
        return novels

    def _catalog(self) -> list[dict[str, Any]]:
        cache = getattr(self, "_catalog_cache", None)
        if cache is None:
            cache = self._build_catalog()
            self._catalog_cache = cache
        return cache

    def _search_url(self, key: str) -> str:
        return f"{self.base_url[0]}search?q={quote(key, safe='')}"

    def search(self, query: str) -> Iterable[SearchResult]:
        words = (query or "").lower().split()
        results: list[SearchResult] = []
        for n in self._catalog():
            if all(w in n["title"].lower() for w in words):
                results.append(SearchResult(title=n["title"], url=self._search_url(n["key"])))
        return results[:50]

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        m = re.search(r"[?&]q=([^&#]+)", self._novel_url)
        if not m:
            raise LNException(f"Expected a search?q=<slug> URL: {self._novel_url}")
        key = unquote(m.group(1))
        entry = next((n for n in self._catalog() if n["key"] == key), None)
        if entry is None:
            raise LNException(f"No novel for {key}")
        self._novel.title = entry["title"]
        self._novel.synopsis = entry["synopsis"]

        seen = set()
        for p in sorted(entry["posts"], key=lambda p: (p["r"], p["n"], p["p"])):
            if p["u"] in seen:
                continue
            seen.add(p["u"])
            self._novel.chapters.append(
                Chapter(
                    id=len(self._novel.chapters) + 1,
                    title=p["t"] or p["l"],
                    url=p["u"],
                    volume=1,
                )
            )
        if not self._novel.chapters:
            raise LNException(f"No chapter posts for {self._novel.title}")
        self._novel.volumes = [Volume(id=1)]

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        for a in body.select("a"):
            if _NAV_LINK_RE.fullmatch(a.get_text(" ", strip=True)):
                a.decompose()
        for el in body.select("p, div, span, h1, h2, h3, h4, b, i"):
            text = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
            if len(text) > 200 or el.find(["img", "iframe"]):
                continue
            if not text or _NAV_RE.match(text) or _CRUMB_LINE_RE.match(text):
                el.decompose()
        return self.cleaner.extract_contents(body)
