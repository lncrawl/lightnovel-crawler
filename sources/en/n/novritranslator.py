"""novritranslator.blogspot.com (NovriTranslator) — English fan translations, Blogger.

The labels are genres, not novels, so the catalog is the static-pages feed:
one ``/p/<slug>.html`` page per novel (a privacy page and one chapter
published as a page are excluded). Each novel page carries the cover, header
fields (original title/author), the synopsis and a TOC ("TOC:"/"Chapter:")
whose links give the chapter order. Numbered TOC links take their titles
(and the novel's genre labels, kept at ≥10% of its chapter posts) from the
posts summary feed.

The in-body links use the custom domain www.novritranslator.net, which
serves scrapers a browser-verification page; the same posts on the
*.blogspot.com host (the canonical host in the pages' canonical tags) serve
full text, so chapter URLs are rewritten to it. Bodies are ``div.post-body``
without the trailing "PREV - TOC - NEXT" nav line. Some novel pages state
"Not MTL!"; sampled chapter bodies are human translations.

Chapters hosted off-site are not read (none seen: every TOC link is a post
or page of this blog).
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)


def collapse_spaces(text: str) -> str:
    return " ".join(str(text or "").split())


_MAX_FEED_PAGES = 20
# Static pages that are never novels (slug without ".html", .search).
_EXCLUDED_PAGE_RE = re.compile(
    r"^(?:home|index|about|contact|privacy(?:-policy)?|disclaimer|terms|faq)(?:-|$)",
    re.IGNORECASE,
)
# A chapter published as a static page: its title is a chapter title
# ("0014: My Grandfather Became My Neighbor (Part 1)"), not a novel page.
_CHAPTER_PAGE_RE = re.compile(r"^\d{2,4}\s*[:：]\s")
_CHAPTER_PATH_RE = re.compile(r"^/(?:\d{4}/\d{2}/[^/]+|p/[^/]+)\.html$")
_TOC_MARKER_RE = re.compile(r"^(?:toc|table of contents|chapters?)\s*:?$", re.IGNORECASE)
_AUTHOR_RE = re.compile(r"^(?:original\s+)?author\s*:\s*(.+)$", re.IGNORECASE)
_ORIGINAL_NAME_RE = re.compile(r"^original\s+(?:name|title)\s*:\s*(.+)$", re.IGNORECASE)
_STATUS_RE = re.compile(r"^status\s*:\s*(ongoing|completed?|hiatus|dropped)\b", re.IGNORECASE)
_NOT_MTL_RE = re.compile(r"^not\s+mtl[.!]*$", re.IGNORECASE)
# The trailing navigation line of a chapter ("PREV - TOC - NEXT").
_NAV_RE = re.compile(
    r"^(?:prev(?:ious)?|toc|next)(?:\s*-\s*(?:prev(?:ious)?|toc|next))*\s*$",
    re.IGNORECASE,
)
_NAV_TEXTS = {"prev", "previous", "next", "toc", "table of contents"}
_LOCKED_RE = re.compile(
    r"this chapter is locked|share to (?:unlock|read)|get instant access to all chapters",
    re.IGNORECASE,
)
_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "complete": NovelStatus.completed.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.cancelled.value,
}


def _alt_link(entry: Dict[str, Any]) -> Optional[str]:
    return next(
        (x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"),
        None,
    )


def _chapter_url(href: str, home: str) -> Optional[str]:
    """A TOC href as a canonical-host chapter URL, or None if not a chapter."""
    path = (urlparse(href).path or "").strip()
    if path.endswith(".html."):
        path = path[:-1]
    if not _CHAPTER_PATH_RE.match(path):
        return None
    return home + path.lstrip("/")


def _slug_key(url: str) -> str:
    """Slug for matching a moved post: lowercase alphanumerics only, with
    leading zeros dropped (``093-day`` vs ``93-day``, ``088day`` vs ``088-day``)."""
    slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1].removesuffix(".html")
    key = re.sub(r"[^a-z0-9]", "", slug.lower())
    return re.sub(r"^0+(?=\d)", "", key)


class NovriTranslatorCrawler(SoupTemplate):
    base_url = [
        "https://novritranslator.blogspot.com/",
        "https://www.novritranslator.net/",
    ]
    language = "en"
    # Novel pages state "Not MTL!"; sampled bodies carry no MTL disclosure.
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        # Pasted .net URLs must not steer the crawl: the .net host bot-walls
        # scrapers while the canonical blogspot host serves full text.
        self.scraper.origin = "https://novritranslator.blogspot.com/"
        self._pages_cache: Optional[List[Dict[str, Any]]] = None
        self._posts_cache: Optional[Dict[str, Tuple[str, Tuple[str, ...]]]] = None

    # -- feeds ---------------------------------------------------------- #

    def _novel_pages(self) -> List[Dict[str, Any]]:
        """Catalog from the static-pages feed: slug/title/url/cover/author."""
        if self._pages_cache is not None:
            return self._pages_cache
        origin = self.scraper.origin
        data = self.scraper.get_json(f"{origin}feeds/pages/default?alt=json&max-results=500")
        pages: List[Dict[str, Any]] = []
        for e in data.get("feed", {}).get("entry") or []:
            link = _alt_link(e) or ""
            if "/p/" not in link:
                continue
            slug = link.rsplit("/p/", 1)[-1]
            title = collapse_spaces(unescape(e.get("title", {}).get("$t", "")))
            if _EXCLUDED_PAGE_RE.search(slug.removesuffix(".html")):
                continue
            if _CHAPTER_PAGE_RE.search(title):
                continue
            cover = None
            content = e.get("content", {}).get("$t", "")
            if content:
                img = self.scraper.make_soup(content).find("img")
                if img and img.get("src"):
                    cover = str(img["src"])
            author = ""
            for a in e.get("author") or []:
                if a.get("name", {}).get("$t"):
                    author = a["name"]["$t"].strip()
                    break
            pages.append(
                {
                    "slug": slug,
                    "title": title,
                    "url": link,
                    "cover": cover,
                    "author": author,
                }
            )
        self._pages_cache = pages
        return pages

    def _posts(self) -> Dict[str, Tuple[str, Tuple[str, ...]]]:
        """Posts summary feed as {chapter URL: (title, labels)}, paged."""
        if self._posts_cache is not None:
            return self._posts_cache
        origin = self.scraper.origin
        posts: Dict[str, Tuple[str, Tuple[str, ...]]] = {}
        total: Optional[int] = None
        start = 1
        for _ in range(_MAX_FEED_PAGES):
            data = self.scraper.get_json(
                f"{origin}feeds/posts/summary?alt=json&max-results=500&start-index={start}"
            )
            feed = data.get("feed", {})
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for e in batch:
                link = _alt_link(e)
                url = _chapter_url(link, origin) if link else None
                if url and url not in posts:
                    labels = tuple(
                        c.get("term", "") for c in e.get("category") or [] if c.get("term")
                    )
                    posts[url] = (
                        collapse_spaces(unescape(e.get("title", {}).get("$t", ""))),
                        labels,
                    )
                    new += 1
            start += len(batch)
            if not batch or new == 0 or (total and start > total):
                break
        self._posts_cache = posts
        return posts

    # -- search --------------------------------------------------------- #

    def _results(self, pages: List[Dict[str, Any]]) -> List[SearchResult]:
        return [SearchResult(title=p["title"], url=p["url"], cover=p["cover"]) for p in pages]

    def search(self, query: str) -> List[SearchResult]:
        words = query.lower().split()
        matched = [
            p
            for p in self._novel_pages()
            if all(w in f"{p['title']} {p['slug']}".lower() for w in words)
        ]
        return self._results(matched)[:50]

    # -- novel ---------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = urlparse(novel.url).path.rstrip("/").rsplit("/", 1)[-1]
        if not slug.endswith(".html"):
            slug += ".html"
        pages = {p["slug"]: p for p in self._novel_pages()}
        page = pages.get(slug)

        origin = self.scraper.origin
        soup = self.scraper.get_soup(f"{origin}p/{slug}")
        body = soup.select_one("div.post-body")
        if not body:
            raise LNException(f"No novel page body at {novel.url}")

        novel.title = page["title"] if page else ""
        if not novel.title and soup.title:
            novel.title = collapse_spaces(soup.title.get_text(" ", strip=True))
        if page and page["author"]:
            novel.translators = [page["author"]]

        img = body.find("img")
        if img:
            novel.cover_url = image_url(self, img)

        # TOC boundary in document order: the "TOC:"/"Chapter:" marker element
        # (chapter links may sit in <p>, <li> or a bare run of anchors).
        tags = list(body.find_all(True))
        marker_pos = next(
            (
                i
                for i, t in enumerate(tags)
                if _TOC_MARKER_RE.match(collapse_spaces(t.get_text(" ", strip=True)))
            ),
            None,
        )
        if marker_pos is None:
            marker_pos = next(
                (
                    i
                    for i, t in enumerate(tags)
                    if t.name == "a" and _chapter_url(str(t.get("href") or ""), origin)
                ),
                len(tags),
            )
        before = [t for t in tags[:marker_pos] if t.name == "p"]
        toc_anchors = [t for t in tags[marker_pos:] if t.name == "a" and t.get("href")]

        # Header fields and synopsis: the paragraphs before the TOC.
        alt_titles: List[str] = []
        synopsis: List[str] = []
        status: Optional[str] = None
        novel.author = ""
        seen_meta = 0
        for p in before:
            text = collapse_spaces(p.get_text(" ", strip=True))
            if not text:
                continue
            seen_meta += 1
            m = _AUTHOR_RE.match(text)
            if m and not novel.author:
                novel.author = m.group(1).split("/")[0].strip()
                continue
            m = _ORIGINAL_NAME_RE.match(text)
            if m:
                alt_titles.append(m.group(1).strip())
                continue
            m = _STATUS_RE.match(text)
            if m:
                status = _STATUS[m.group(1).lower()]
                continue
            if _NOT_MTL_RE.match(text):
                continue
            if seen_meta <= 3 and _CJK_RE.search(text) and not re.search(r"[A-Za-z]", text):
                alt_titles.append(re.sub(r"\s+", "", text))
                continue
            synopsis.append(text)
        # A CJK-only original title can sit in a bare <span> outside any <p>
        # (e.g. Surviving The Fourth Natural Disaster), so the <p> scan above
        # misses it: also scan the pre-TOC non-<p> lines.
        for t in tags[:marker_pos]:
            if t.name in ("p", "script", "style") or any(
                parent.name == "p" for parent in t.parents()
            ):
                continue
            text = collapse_spaces(t.get_text(" ", strip=True))
            if text and _CJK_RE.search(text) and not re.search(r"[A-Za-z]", text):
                alt_titles.append(re.sub(r"\s+", "", text))
        novel.synopsis = "\n\n".join(synopsis)
        novel.alternative_titles = [t for t in dict.fromkeys(alt_titles) if t and t != novel.title]
        novel.status = status or NovelStatus.unknown.value

        # Chapters: every chapter link from the TOC marker on. A dated TOC
        # link missing from the posts feed is a moved post (resolve it by
        # slug) or a dead link to an unposted chapter (drop and log it);
        # page chapters ("/p/...") are not in the posts feed and are kept.
        try:
            posts = self._posts()
        except LNException:
            logger.warning("Posts feed unavailable for %s; trusting the TOC", slug)
            posts = {}
        toc_urls = set()
        for a in toc_anchors:
            u = _chapter_url(str(a["href"]), origin)
            if u:
                toc_urls.add(u)
        moved = [u for u in posts if u not in toc_urls and not urlparse(u).path.startswith("/p/")]
        seen = set()
        label_sets: List[List[str]] = []
        novel.volumes = []
        novel.chapters = []
        novel.add_volume(id=1)
        for a in toc_anchors:
            url = _chapter_url(str(a["href"]), origin)
            if not url or url in seen:
                continue
            if urlparse(url).path.rstrip("/") == f"/p/{slug}":
                continue
            text = collapse_spaces(a.get_text(" ", strip=True))
            if text.lower() in _NAV_TEXTS:
                continue
            if posts and url not in posts and "/p/" not in urlparse(url).path:
                key = _slug_key(url)
                matches = [u for u in moved if _slug_key(u) == key or _slug_key(u).endswith(key)]
                if len(matches) == 1:
                    url = matches[0]
                    moved.remove(url)
                else:
                    logger.warning("Dropped dead TOC link %s of %s", url, slug)
                    continue
            if url in seen:
                continue
            seen.add(url)
            title = text
            if not re.search(r"[A-Za-z]{2,}", title):
                title = posts.get(url, ("", ()))[0] or title
            novel.add_chapter(title=title, url=url, volume=1)
            if url in posts and posts[url][1]:
                label_sets.append(list(posts[url][1]))
        if not novel.chapters:
            raise LNException(f"No chapters in the TOC of {novel.url}")

        # Genres: labels carried by at least 10% of the novel's chapter posts
        # (minimum 2 posts). The labelling changed part-way through some
        # novels, so a label added from ~chapter 100 on sits below half yet
        # is a real genre; the 10% floor still drops one-off strays.
        if label_sets:
            counts: Dict[str, int] = {}
            for labels in label_sets:
                for label in set(labels):
                    counts[label] = counts.get(label, 0) + 1
            minimum = max(2, len(label_sets) / 10)
            novel.genres = [
                label for label, n in sorted(counts.items(), key=lambda kv: -kv[1]) if n >= minimum
            ]

    # -- chapter -------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = soup.select_one("div.post-body")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        if _LOCKED_RE.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        for p in body.find_all("p"):
            if _NAV_RE.match(collapse_spaces(p.get_text(" ", strip=True))):
                p.decompose()
        result = self.cleaner.extract_contents(body)
        if len(result.split()) < 20:
            raise LNException(f"Stub chapter (no prose body): {chapter.url}")
        chapter.body = result
