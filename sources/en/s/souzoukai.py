"""souzoukai.home.blog (Souzoukai Imagination) — fan translations of Japanese light and
web novels, read through the public WordPress.com API.

Every post sits in the default category, so a novel is the name at the head of its
chapter titles ("Ruri to Yuri to Hime to Majo Chapter 12" -> that novel; prologues and
side chapters belong to it too). A name with fewer than two chapter posts is not a
novel: one-off teasers and the image-only manga chapters (tagged Manga) drop out that
way. Search builds the catalog on demand.

Each novel's oldest non-chapter post (its "New Translation Project" announcement) carries
the author credit, the original status and the synopsis, which ``read_novel`` reads
from there. The front-end answers a JavaScript browser check, so nothing is fetched
from it: chapter text is the post ``content`` of the API.
"""

from __future__ import annotations

from collections import Counter
from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, urlparse

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_MAX_PAGES = 50
_FIELDS = "ID,title,URL,content,categories,tags,date"
# Part of the catalog cache key: bump it when the catalog rules change, so old rows are not reused.
_CATALOG_VERSION = 1
_MIN_CHAPTERS = 2
# Novel name at the head of a chapter title: "<Novel> Chapter 12", "<Novel> Prolouge",
# "<Novel> Side Chapter 1".
_CHAPTER_TITLE_RE = re.compile(
    r"^(.+?)\s+(?:Side\s+)?(?:Chapter|Prolouge|Prologue)\b", re.IGNORECASE
)
# Image chapters (comics and 4-koma), never read as novel chapters.
_MANGA_RE = re.compile(r"\bmanga\b|4-koma", re.IGNORECASE)
_MANGA_TAGS = {"manga", "4-koma"}
# Author credit of an announcement post. The English "Author:" is preferred (the "作者："
# credit usually repeats it in Japanese), with the Japanese as the fallback.
_AUTHOR_RE = re.compile(
    r"\bAuthor\s*[:：]\s*(.+?)(?=\s*(?:Status\s*[:：]|Illustrations?\s*[:：]|https?:|【|$))",
    re.IGNORECASE,
)
_AUTHOR_JP_RE = re.compile(
    r"作者\s*[:：]\s*(.+?)(?=\s*(?:Status\s*[:：]|Illustrations?\s*[:：]|https?:|【|$))"
)
_BYLINE_RE = re.compile(r"Story and Illustrations by\s*:\s*(.+?)\s+Concept\s*:", re.IGNORECASE)
_STATUS_WORDS = (
    ("complet", NovelStatus.completed),
    ("ongoing", NovelStatus.ongoing),
    ("hiatus", NovelStatus.hiatus),
)
# Paragraphs of an announcement that are metadata, not synopsis.
_META_RE = re.compile(
    r"^(?:author|status|illustration|illustrations|story and illustrations by|concept|synopsis"
    r"|original table of contents|作者|イラスト)\b|^original$|^table of contents$"
    r"|syosetu\.com|alphapolis|kakuyomu",
    re.IGNORECASE,
)
# A bracketed skill/status line of an announcement, not synopsis text.
_BRACKET_RE = re.compile(r"^【[^】]*】\.?$")
# Translator's afterword that closes an announcement synopsis.
_AFTERWORD_RE = re.compile(r"^\s*(?:\(?\s*(?:A\.N\.|TL note|TLN\b))", re.IGNORECASE)
# Site navigation left at the foot of a chapter ("Previous ToC Next").
_NAV_WORDS_RE = re.compile(
    r"\b(?:previous|next|chapter|toc|table|of|contents|project|page)\b", re.IGNORECASE
)


def _is_nav_only(text: str) -> bool:
    """A short paragraph that is nothing but previous/next/contents navigation."""
    if len(text) > 200:
        return False
    rest = re.sub(r"[^a-z0-9]", "", _NAV_WORDS_RE.sub(" ", text.lower()))
    return not rest


def _title_base(post: dict[str, Any]) -> str | None:
    """Novel name of a chapter post, from its title; None for announcements,
    one-shots, introductions and manga chapters."""
    title = unescape(str(post.get("title") or "")).strip()
    if _MANGA_RE.search(title):
        return None
    tags = {
        unescape(str(t.get("name") or "")).strip().lower()
        for t in (post.get("tags") or {}).values()
    }
    if tags & _MANGA_TAGS:
        return None
    m = _CHAPTER_TITLE_RE.match(title)
    if not m:
        return None
    return m.group(1).strip() or None


def _status_of(text: str) -> NovelStatus:
    m = re.search(r"Status\s*[:：]\s*(.{0,60})", text, re.IGNORECASE)
    if not m:
        return NovelStatus.unknown
    seg = m.group(1).lower()
    for word, status in _STATUS_WORDS:
        if word in seg:
            return status
    return NovelStatus.unknown


def _stated_chapters(text: str) -> int | None:
    """Chapter count stated beside the announcement's status, if any
    ("Status: 31 Chapters (Completed)"). It counts the original work."""
    m = re.search(
        r"Status\s*[:：]\s*(\d+)\s*Chapters?\b"
        r"|(\d+)\s*Chapters?\s*\(\s*Completed\s*\)",
        text,
        re.IGNORECASE,
    )
    if not m:
        return None
    return int(m.group(1) or m.group(2))


class SouzoukaiCrawler(WordPressComBlogTemplate):
    base_url = ["https://souzoukai.home.blog/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self._rows_cache: list[dict[str, Any]] | None = None
        self._posts_cache: list[dict[str, Any]] | None = None

    # ---- posts ---------------------------------------------------------

    def _all_posts(self) -> list[dict[str, Any]]:
        """Every post, oldest first. Raises rather than return part of them: a catalog built on
        part of the list would be cached as complete."""
        host = urlparse(self.home_url).netloc
        posts: list[dict[str, Any]] = []
        handle = None
        seen: set[str] = set()
        for _ in range(_MAX_PAGES):
            url = f"{_API}{host}/posts/?number=100&order=ASC&fields={_FIELDS}"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url)
            batch = data.get("posts") or []
            posts += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle:
                return posts
            if not batch or handle in seen:
                raise LNException(f"Post list of {host} ends early after {len(posts)} posts")
            seen.add(handle)
        raise LNException(f"More than {_MAX_PAGES} pages of posts on {host}: not read in full")

    def _posts(self) -> list[dict[str, Any]]:
        if self._posts_cache is None:
            self._posts_cache = self._all_posts()
        return self._posts_cache

    # ---- catalog -------------------------------------------------------

    def _build_rows(self) -> list[dict[str, Any]]:
        counts: Counter[Any] = Counter()
        shown: dict[str, str] = {}
        for post in self._posts():
            base = _title_base(post)
            if not base:
                continue
            counts[base.lower()] += 1
            shown.setdefault(base.lower(), base)
        rows = [
            {"title": shown[k], "count": n} for k, n in counts.most_common() if n >= _MIN_CHAPTERS
        ]
        if len(rows) < 5:
            raise LNException(f"Only {len(rows)} novels on {self.home_url}")
        return rows

    def _rows(self, build: bool = False) -> list[dict[str, Any]]:
        if self._rows_cache is None:
            self._rows_cache = self._build_rows()
        return self._rows_cache

    def _novel_url(self, title: str) -> str:
        """The novel's tag archive: announcements and chapters are tagged
        with the novel name, so ``tag/<slug>/`` lists its posts, while the
        bare ``<slug>/`` form redirects to the first chapter post."""
        return f"{self.home_url}tag/{slugify(title)}/"

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [
            SearchResult(title=r["title"], url=self._novel_url(r["title"]))
            for r in self._rows()
            if all(t in r["title"].lower() for t in terms)
        ][:50]

    # ---- announcement (author / status / synopsis) ---------------------

    def _intro_post(self, title: str) -> dict[str, Any] | None:
        """The novel's announcement post: the oldest non-chapter post filed under its tag."""
        for post in self._posts():
            if _title_base(post) is not None:
                continue
            tags = {
                unescape(str(t.get("name") or "")).strip()
                for t in (post.get("tags") or {}).values()
            }
            if title in tags:
                return post
        return None

    def _intro_info(self, title: str) -> tuple[str, NovelStatus, str, int | None]:
        """(author, status, synopsis, stated chapter count) from the novel's
        announcement post. The status and count describe the original work."""
        post = self._intro_post(title)
        if post is None:
            logger.warning("No tagged announcement post found for %s", title)
            return "", NovelStatus.unknown, "", None
        soup = self.make_soup(post.get("content") or "")
        paras = [" ".join(p.get_text(" ", strip=True).split()) for p in soup.find_all("p")]
        paras = [p for p in paras if p]
        text = " ".join(paras)

        author = ""
        m = _AUTHOR_RE.search(text) or _AUTHOR_JP_RE.search(text)
        if m:
            author = re.split(r"\s+(?:Status|Illustrations?)\s*[:：]", m.group(1).strip())[0].strip(
                " ,"
            )
        if not author:
            m = _BYLINE_RE.search(text)
            author = m.group(1).strip() if m else ""

        # Under a "Synopsis"/"Description" heading the blurb is the paragraphs right
        # after it, up to the next metadata paragraph. Without such a heading, the
        # synopsis starts after the last metadata paragraph near the top (titles,
        # author/status lines, source links); with neither anchor, what follows is
        # blog chatter and chapter-link lists, not a synopsis: report none.
        heading = next(
            (
                i
                for i, para in enumerate(paras)
                if re.fullmatch(r"(?:synopsis|description)\s*:?", para, re.IGNORECASE)
            ),
            None,
        )
        if heading is not None:
            stop_at_meta = True
            start = heading + 1
        else:
            stop_at_meta = False
            start = 0
            for i, para in enumerate(paras[:8]):
                if _META_RE.search(para) or para.startswith("【"):
                    start = i + 1
            if start == 0:
                return author, _status_of(text), "", _stated_chapters(text)
        synopsis: list[str] = []
        for para in paras[start:]:
            if _AFTERWORD_RE.match(para):
                break
            if stop_at_meta and _META_RE.search(para):
                break
            if _META_RE.search(para) or (len(para) < 120 and _BRACKET_RE.match(para)):
                continue
            # A bare list of chapter links, not prose.
            if len(para) < 160 and para.count("Chapter") >= 3:
                if stop_at_meta:
                    break
                continue
            if para.lower().startswith("concept:"):
                para = para[len("Concept:") :].strip()
            if para:
                synopsis.append(para)
        return author, _status_of(text), "\n\n".join(synopsis), _stated_chapters(text)

    # ---- template hooks ------------------------------------------------

    def novel_key(self, post: dict[str, Any]) -> str | None:
        return _title_base(post)

    def _title_for_url(self) -> str | None:
        """Novel title for this URL, derived from the posts already fetched
        for this instance (both the ``tag/<slug>/`` archive form returned by
        browse/search and the bare ``<slug>/`` form end in the same slug).
        Only when no post-derived title matches do we fall back to one
        targeted catalog rebuild."""
        want = slugify(unquote_last(self.novel_url))
        counts: Counter[Any] = Counter()
        shown: dict[str, str] = {}
        for post in self._posts():
            base = _title_base(post)
            if not base:
                continue
            counts[base.lower()] += 1
            shown.setdefault(base.lower(), base)
        title = next(
            (
                shown[k]
                for k, n in counts.items()
                if n >= _MIN_CHAPTERS and slugify(shown[k]) == want
            ),
            None,
        )
        if title is not None:
            return title
        return next(
            (r["title"] for r in self._rows(build=True) if slugify(r["title"]) == want),
            None,
        )

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        title = self._title_for_url()
        if title is None:
            raise LNException(f"Not a novel of this site: {self.novel_url}")
        self.novel_title = title
        author, status, synopsis, stated = self._intro_info(title)
        self.novel_author = author
        self.novel_synopsis = synopsis
        # The announcement's status and chapter count describe the original
        # work, not this translation: only call the translation completed
        # when every stated chapter was actually read here (JK Hirowaremashita
        # states 31 original chapters; this blog holds fewer, so its
        # translation is not complete). Otherwise it stays unknown.
        if status is NovelStatus.completed and (stated is None or len(self.chapters) < stated):
            logger.warning(
                "%s: announcement states %s original chapter(s) but %d were "
                "read here; not marking the translation completed",
                title,
                stated,
                len(self.chapters),
            )
            status = NovelStatus.unknown
        self.status = status
        # The front-end cannot be read for an og:description; the synopsis stands on
        # the announcement post alone.
        self.last_soup = None

    def _download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.make_soup(super()._download_chapter_body(chapter) or "")
        for el in list(soup.find_all(["p", "div"])):
            if not el.find("img") and _is_nav_only(" ".join(el.get_text(" ", strip=True).split())):
                el.decompose()
        return self.cleaner.extract_contents(soup.body or soup)


def unquote_last(url: str) -> str:
    return urlparse(url).path.rstrip("/").split("/")[-1]
