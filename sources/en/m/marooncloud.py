"""marooncloud.blogspot.com - English translations of web novels, Blogger.

The blog has no labels and no novel pages, so a novel is found from its post titles: the text
before the chapter marker ("Chapter N", or a trailing " - N") is the novel's name. The whole
post feed is walked once (sequential requests, ``start-index`` advanced by what each page
returns); ``search`` filters the catalog built from that feed. A novel needs at least two posts to be listed. Posts without a novel name
(announcements) are not listed.

Chapters are read from the post page. Translator and editor credit lines and navigation are
removed from the chapter text and recorded as translators / editors. Translator notes are kept.
A post with no chapter marker ("The Evil Cub ...", "It Turns out ... [Quick Wear]") is attached to the
known novel whose name its title starts with, when its body is long enough to be a chapter, and is
placed by date among the numbered chapters. Off-site chapters are not read.
"""

from collections import OrderedDict
from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

from slugify import slugify

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    SearchResult,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import tag_text

logger = logging.getLogger(__name__)

_MAX_PAGES = 60  # 150 posts per request: the cap is far above the post count
_MIN_CHAPTERS = 2  # a novel has at least this many posts
_BLOCKS = ["p", "div", "span", "center", "h2", "h3", "h4"]
_BODY = "div.post-body.entry-content, div.post-body, .entry-content, .prose"
# A post with no chapter marker is a chapter of a novel only with a body this long (announcements are shorter).
_LOOSE_MIN = 300

# The novel name is the text before a chapter marker, or before a trailing " - <number>".
_MARKER = re.compile(
    r"^(?P<name>.+?)\s*[—–:|-]?\s*(?:Chapter|Ch\.|Episode|Volume|Vol\.|Part|Prologue|Epilogue)\b",
    re.IGNORECASE,
)
_NUMBERED = re.compile(r"^(?P<name>.+?)\s*[-–—]\s*(?P<num>\d+(?:\.\d+)?)\s*$")
_NUMBER = re.compile(r"(\d+(?:\.\d+)?)")
_ROLES = r"TLC?|PR|Translators?|Editors?|Proofreaders?|Cleaners?"
_CREDIT = re.compile(rf"^\s*(?:{_ROLES})\s*:\s*[^.!?]{{1,60}}$", re.IGNORECASE)
_CREDIT_PAIR = re.compile(
    rf"\b({_ROLES})\s*:\s*([^.!?]{{1,60}}?)(?=\s+(?:{_ROLES})\s*:|$)", re.IGNORECASE
)
_NAV_WORDS = {
    "previous",
    "prev",
    "next",
    "toc",
    "index",
    "chapter",
    "post",
    "back",
    "home",
}
_NAV_JUNK = re.compile(r"[\[\]|•·/→←»«<>]+")


def _is_nav(t: str) -> bool:
    words = _NAV_JUNK.sub(" ", t or "").lower().split()
    return bool(words) and len(words) <= 6 and all(w in _NAV_WORDS for w in words)


_NAME = re.compile(r"^[A-Z][\w'’.\-]*(?:\s+[A-Z][\w'’.\-]*){0,2}$")


def _credits(t: str) -> List[Tuple[Any, ...]]:
    """(role, [names]) pairs of a credit line; a translator's note is not a credit."""
    if not _CREDIT.match(t):
        return []
    out: List[Any] = []
    for label, value in _CREDIT_PAIR.findall(t):
        names = [x.strip(" .") for x in re.split(r"\s*(?:&|/|,|\band\b)\s*", value)]
        names = [x for x in names if x and _NAME.match(x) and not re.search(r"\d", x)]
        if names:
            out.append((label, names))
    return out


def _name_and_number(title: str) -> Tuple[Any, ...]:
    """(novel name, chapter number text or '') for a post title, or (None, '')."""
    t = unescape(title or "").strip()
    m = _MARKER.match(t)
    if m:
        name = m.group("name").strip(" -–—:|~")
        rest = t[m.end() :]
        n = _NUMBER.search(rest)
        return (name or None), (n.group(1) if n else "")
    m = _NUMBERED.match(t)
    if m:
        return m.group("name").strip(" -–—:|~") or None, m.group("num")
    return None, ""


def _chapter_title(title: str, novel: str) -> str:
    t = unescape(title or "").strip()
    rest = re.sub(rf"^{re.escape(novel)}\s*[-–—:|]*\s*", "", t, flags=re.IGNORECASE).strip()
    if rest and re.fullmatch(r"\d+(?:\.\d+)?", rest):
        return f"Chapter {rest}"
    return rest or t


def _alt_link(entry: Dict[str, Any]) -> Optional[str]:
    return next((x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"), None)


def _order(ch: Dict[str, Any]) -> Tuple[Any, ...]:
    n = float(ch["n"]) if ch.get("n") else None
    return (0, n, ch["p"]) if n is not None else (1, 0.0, ch["p"])


def _words(s: str) -> List[str]:
    return re.findall(r"\w+", s.lower())


def _owner(title: str, groups: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The novel whose name (two words or more) the title starts with, word by word; the longest wins."""
    tw = _words(title)
    best, best_len = None, 0
    for name, g in groups.items():
        nw = _words(name)
        if len(nw) >= 2 and len(nw) > best_len and tw[: len(nw)] == nw:
            best, best_len = g, len(nw)
    return best


def _insert_by_date(chapters: List[Dict[str, Any]], post: Dict[str, Any]) -> None:
    """Insert after the last chapter published on or before the post; first if there is none."""
    pos = 0
    for i, ch in enumerate(chapters):
        if ch["p"] <= post["p"]:
            pos = i + 1
    chapters.insert(pos, post)


class MaroonCloudCrawler(CrawlerTemplate):
    base_url = ["https://marooncloud.blogspot.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    # -- catalog ------------------------------------------------------- #

    def _walk_feed(self) -> List[Dict[str, Any]]:
        entries: List[Dict[str, Any]] = []
        seen = set()
        start = 1
        total: Optional[int] = None
        for page in range(_MAX_PAGES):
            data = self.scraper.get_json(
                f"{self._home()}feeds/posts/default?alt=json&max-results=150&start-index={start}"
            )
            feed = data.get("feed", {})
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for e in batch:
                link = _alt_link(e)
                if link and link not in seen:
                    seen.add(link)
                    entries.append(e)
                    new += 1
            if not batch or new == 0 or (total and len(seen) >= total):
                break
            start += len(batch)
        else:
            raise LNException(f"Post feed exceeds {_MAX_PAGES} pages")
        if total and len(entries) < total:
            raise LNException(f"Post feed incomplete: {len(entries)} of {total} posts")
        return entries

    def _add_credits(self, g: Dict[str, Any], content: str) -> None:
        for el in self.scraper.make_soup(content).find_all(["p", "div", "span"]):
            for label, names in _credits(tag_text(el)):
                target = g["tl"] if label.upper().startswith("TL") else g["ed"]
                target.extend(x for x in names if x not in target)

    def _build_catalog(self) -> List[Dict[str, Any]]:
        groups: OrderedDict[str, Dict[str, Any]] = OrderedDict()
        loose: List[Tuple[Any, ...]] = []  # (post, body) of posts with no chapter marker
        for e in self._walk_feed():
            raw = e.get("title", {}).get("$t", "")
            name, number = _name_and_number(raw)
            link = _alt_link(e)
            if not link:
                continue
            content = e.get("content", {}).get("$t", "")
            post = {
                "t": unescape(raw).strip(),
                "u": link,
                "n": number,
                "p": e.get("published", {}).get("$t", ""),
            }
            if not name:
                loose.append((post, content))
                continue
            g = groups.setdefault(
                name, {"name": name, "chapters": [], "loose": [], "tl": [], "ed": []}
            )
            self._add_credits(g, content)
            g["chapters"].append(post)
        for post, content in loose:
            owner = _owner(post["t"], groups)
            if owner is None or len(tag_text(self.scraper.make_soup(content))) < _LOOSE_MIN:
                continue
            self._add_credits(owner, content)
            owner["loose"].append(post)
        out: List[Any] = []
        for g in groups.values():
            chapters = sorted(g["chapters"], key=_order)
            for post in sorted(g["loose"], key=lambda c: c["p"]):
                _insert_by_date(chapters, post)
            if len(chapters) < _MIN_CHAPTERS:
                continue
            g["chapters"] = chapters
            del g["loose"]
            out.append(g)
        if not out:
            raise LNException("No novels found in the post feed")
        return out

    def _catalog(self) -> List[Dict[str, Any]]:
        return self._build_catalog()

    def _novel_url(self, name: str) -> str:
        return f"{self._home()}{slugify(name)}/"

    def _result(self, g: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=g["name"],
            url=self._novel_url(g["name"]),
            info=f"{len(g['chapters'])} chapters",
        )

    def search(self, query: str) -> List[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        out = [
            self._result(g) for g in self._catalog() if all(t in g["name"].lower() for t in terms)
        ]
        return out[:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = unquote(urlparse(novel.url).path.rstrip("/").split("/")[-1])
        group = next((g for g in self._catalog() if slugify(g["name"]) == slug), None)
        if group is None:
            raise LNException(f"No novel found for slug '{slug}'")
        novel.title = group["name"]
        novel.translators = list(group["tl"])
        novel.editors = list(group["ed"])
        novel.add_volume(id=1)
        for ch in group["chapters"]:
            novel.add_chapter(
                title=_chapter_title(ch["t"], group["name"]),
                url=ch["u"],
                volume=1,
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one(_BODY)
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        for el in body.find_all(_BLOCKS):
            t = tag_text(el)
            if _credits(t) or _is_nav(t):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
