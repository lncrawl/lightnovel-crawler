"""howdeadhowdead.blogspot.com (How Dead How Dead) — English web-novel
translations, on Blogger.

Each novel is one blog post that works as its index: the post's body links the
chapter pages (static pages under ``/p/``) in reading order. A post is a novel
when it links at least ``MIN_CHAPTER_LINKS`` chapter pages, so a newly posted
novel shows up with no code edit. The post is the novel page: title, synopsis,
original author, status label and chapter list all come from it.

Only chapters hosted on this blog are read. A post may say that more chapters
are on another site: those are not in the list, so the list can be shorter than
the novel.
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast
from urllib.parse import urlsplit

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

#: fewer chapter links than this and a post is not a novel index
MIN_CHAPTER_LINKS = 3
#: feed pages read at most (150 posts each)
_MAX_PAGES = 10
_FEED_PAGE = 150

#: status words used as post labels, as site-level vocabulary
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.cancelled.value,
}
#: chapter-page slugs and link texts that are site navigation, not chapters
_NAV_SLUG = re.compile(
    r"(?:^|-)(?:previous|next|chapter-index|index|table-of-contents?|toc)(?:-|$)",
    re.IGNORECASE,
)
_NAV_TEXT = re.compile(r"^(?:previous|next|index|top|back|home)\b", re.IGNORECASE)
#: body lines that end the synopsis (headers, ads, donation pleas)
_SYNOPSIS_END = re.compile(
    r"^(?:table of contents?|chapters?\b|prologue\b|if you |every little|or$|subscribe|"
    r"treat me|original author|published on|ko-?fi|the link in nu)",
    re.IGNORECASE,
)


class HowDeadHowDeadCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://howdeadhowdead.blogspot.com/"]
    language = "en"

    def initialize(self) -> None:
        # Translator footers repeated under every chapter body.
        self.cleaner.bad_text_regex.update(
            {
                r"Previous Chapter",
                r"Chapter Index",
                r"Subscribe to my YouTube",
                r"Treat me to a Ko-?Fi",
                r"Your gift will give me the strength",
                r"LDP9",
                r"I would be grateful for your support",
            }
        )

    # -- catalog ------------------------------------------------------- #

    def _chapter_links(self, root: Any) -> list[tuple[str, str]]:
        """(absolute url, link text) of the chapter pages linked from ``root``,
        in document order, without duplicates or site navigation."""
        host = urlsplit(self.home_url).netloc.removeprefix("www.")
        seen = set()
        out: list[tuple[str, str]] = []
        for a in root.select("a[href]"):
            href = a.get("href", "")
            parts = urlsplit(href)
            if parts.netloc.removeprefix("www.") != host or not parts.path.startswith("/p/"):
                continue
            slug = parts.path[len("/p/") :]
            if not slug.endswith(".html") or "/" in slug:
                continue
            text = " ".join(a.get_text(" ", strip=True).split())
            if _NAV_SLUG.search(slug[:-5]) or _NAV_TEXT.match(text):
                continue
            url = f"{self.home_url}p/{slug}"
            if url in seen:
                continue
            seen.add(url)
            out.append((url, text or slug[:-5]))
        return out

    def _index_posts(self) -> list[dict[str, Any]]:
        """Blog posts whose body is a chapter index (feed order, newest first)."""
        posts: list[dict[str, Any]] = []
        start = 1
        for _ in range(_MAX_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default?alt=json"
                f"&max-results={_FEED_PAGE}&start-index={start}"
            )
            feed = data.get("feed", {})
            batch = feed.get("entry") or []
            posts.extend(batch)
            start += len(batch)
            total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            if not batch or start > total:
                break
        else:
            logger.warning("Stopped after %d feed pages: later posts not read", _MAX_PAGES)

        indexes: list[Any] = []
        for e in posts:
            html = e.get("content", {}).get("$t", "")
            if len(self._chapter_links(self.raw_make_soup(html))) >= MIN_CHAPTER_LINKS:
                indexes.append(e)
        return indexes

    @staticmethod
    def _post_url(entry: dict[str, Any]) -> str | None:
        for link in entry.get("link", []):
            if link.get("rel") == "alternate":
                return cast("str | None", link.get("href"))
        return None

    @staticmethod
    def _status_of(labels: list[str]) -> str:
        for label in labels:
            status = _STATUS.get(label.strip().lower())
            if status:
                return status
        return NovelStatus.unknown.value

    def search(self, query: str) -> list[SearchResult]:
        words = query.lower().split()
        return [r for r in self._catalog() if all(w in r.title.lower() for w in words)][:50]

    def _catalog(self) -> list[SearchResult]:
        results: list[SearchResult] = []
        for e in self._index_posts():
            url = self._post_url(e)
            if not url:
                continue
            title = " ".join(e.get("title", {}).get("$t", "").split())
            html = e.get("content", {}).get("$t", "")
            count = len(self._chapter_links(self.raw_make_soup(html)))
            labels = [c.get("term", "") for c in e.get("category", [])]
            status = self._status_of(labels)
            info = (
                f"{status} · {count} chapters"
                if status != NovelStatus.unknown.value
                else f"{count} chapters"
            )
            results.append(SearchResult(title=title, url=url, info=info))
        return results

    # -- novel --------------------------------------------------------- #

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        soup = self.raw_soup(self.novel_url)
        post = soup.select_one("div.post-body")
        if post is None:
            raise LNException(f"No post body at {self.novel_url}")

        title = soup.select_one("h3.post-title, h1.post-title")
        novel.title = " ".join((title.get_text(" ", strip=True) if title else "").split())
        if not novel.title:
            raise LNException(f"No title at {self.novel_url}")

        labels = [a.get_text(" ", strip=True) for a in soup.select("a[href*='/search/label/']")]
        novel.status = self._status_of(labels)

        lines = [x.strip() for x in post.get_text("\n", strip=True).split("\n") if x.strip()]
        novel.author = self._line_after(lines, "Original Author") or ""
        novel.synopsis = self._synopsis(lines)

        img = post.select_one("img")
        if img:
            novel.cover_url = self.image_url(img)

        for url, text in self._chapter_links(post):
            novel.chapters.append(
                Chapter(id=len(novel.chapters) + 1, title=text, url=url, volume=1)
            )
        if not novel.chapters:
            raise LNException(f"No chapter links in {self.novel_url}")
        novel.volumes = [Volume(id=1)]

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        # The novel title is repeated as a line in many chapter bodies.
        title = " ".join(getattr(self, "_novel_title", "").split()).lower()
        for el in body.find_all(["p", "div", "h1", "h2", "h3", "h4", "b", "strong", "span"]):
            if " ".join(el.get_text(" ", strip=True).split()).lower() == title:
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return

    @staticmethod
    def _line_after(lines: list[str], head: str) -> str | None:
        for i, line in enumerate(lines[:-1]):
            if line.lower().rstrip(":") == head.lower() and not _SYNOPSIS_END.match(lines[i + 1]):
                return lines[i + 1]
        return None

    @staticmethod
    def _synopsis(lines: list[str]) -> str:
        """Lines after the SYNOPSIS header, up to the first chapter list or ad."""
        start = next((i + 1 for i, x in enumerate(lines) if x.lower() == "synopsis"), None)
        if start is None:
            return ""
        block: list[str] = []
        for line in lines[start:]:
            if _SYNOPSIS_END.match(line):
                break
            block.append(line)
        return "\n".join(block)
