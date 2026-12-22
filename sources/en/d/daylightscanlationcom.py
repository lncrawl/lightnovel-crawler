"""daylightscanlationcom.wordpress.com — Daylight Scanlation, WordPress.com blog.

Catalog: the blog's novel info posts (one WordPress.com API call).
Novel: its info post. The body links the chapters as root-level slugs
(``/sss-chapter-02/``), except chapter 1 of some novels, linked as ``?page_id=N``.
Chapter bodies are ``div.entry-content``.
Info posts sometimes carry "Author:" and "DESCRIPTION:" paragraphs; otherwise the
leading prose is the synopsis. Titles carry ``(R18)``/``(R19)`` and ``[DROPPED]``
markers.
"""

from __future__ import annotations

from collections.abc import Sequence
from html import unescape
import re
from typing import Any, cast
from urllib.parse import urlparse

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcom_html import WPComHTMLTemplate
from lncrawl.utils.source_tools import drop_matching

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_NAV = r"^\W*([Pp]revious|PREVIOUS|[Dd]etails|DETAILS|[Nn]ext|NEXT)(\W+([Pp]revious|PREVIOUS|[Dd]etails|DETAILS|[Nn]ext|NEXT))*\W*$"
# Comment-widget and donation boilerplate that ends some chapter bodies.
_BOILERPLATE = (
    r"Leave a Reply|Liked by \d+ person|Cancel reply|we don.t pay as we admins"
    r"|buymeacoffee|consider donat|recruiting staff|If you like what we are doing"
)
# Language and status labels, not genres.
_NOT_TAG = re.compile(r"novel|^(completed|ongoing|dropped|hiatus)$", re.IGNORECASE)
_STATUS = {
    "completed": NovelStatus.completed,
    "ongoing": NovelStatus.ongoing,
    "dropped": NovelStatus.cancelled,
}


# "Author:", "AUTHOR –", "Author:-" and "Author：" all label the author.
_AUTHOR_RE = re.compile(r"\s*author\s*[:：–—-]\s*(.*)", re.IGNORECASE)
# Translator and note lines that some info posts put among the synopsis paragraphs.
# The author's hiatus remark is note text too; the premise sentence after it is kept.
_NOTE_RE = re.compile(
    r"^(T/N\b|Reason to be dropped|Author[’']s Note|It has been a long time since I wrote\b"
    r"|(Translator|Editor|Proofreader|Raw Provider)\s*[:/–—-])",
    re.IGNORECASE,
)
# The translator's note that ends the blurb: nothing after it is synopsis.
_NOTE_END_RE = re.compile(r"^Reason to be dropped", re.IGNORECASE)
# Aggregator begging line that some chapter bodies end with.
_DISCORD = r"discord\.gg|[Jj]oin our [Dd]iscord"


def _clean_title(title: str) -> str:
    """Drop the ``(R15)`` and ``[DROPPED]`` markers."""
    return re.sub(r"\s*(\[[^\]]*\]|\(R\d+\))", "", unescape(title)).strip()


def _paragraphs(page: PageSoup) -> list[Any]:
    body = page.select_one("div.entry-content")
    return [p for p in body.find_all("p") if p.get_text(strip=True)] if body else []


def _author(paras: list[Any]) -> str:
    texts = [p.get_text(" ", strip=True) for p in paras]
    for i, t in enumerate(texts):
        m = _AUTHOR_RE.match(t)
        if m:
            rest = re.sub(r"^[\s\-–—:：]+", "", m.group(1)).strip()
            return rest or (texts[i + 1] if i + 1 < len(texts) else "")
    return ""


def _synopsis(paras: list[Any]) -> str:
    """Paragraphs after "DESCRIPTION:" if present, else the leading prose.

    Stops at the first paragraph holding a link (the chapter list or a button).
    """
    texts = [p.get_text(" ", strip=True) for p in paras]
    start = next((i + 1 for i, t in enumerate(texts) if t.upper().startswith("DESCRIPTION")), 0)
    out: list[str] = []
    skip_next = False
    for p, t in zip(paras[start:], texts[start:]):
        if p.select_one("a[href]") or len(out) >= 20:
            break
        if _NOTE_END_RE.match(t):
            break
        if skip_next:
            skip_next = False
            continue
        m = _AUTHOR_RE.match(t)
        if m and not m.group(1).strip():
            # A bare "Author:" label: the name is in the next paragraph.
            skip_next = True
            continue
        if m or _NOTE_RE.match(t):
            continue
        out.append(t)
    return "\n".join(out)


class DaylightScanlationCrawler(WPComHTMLTemplate):
    base_url = ["https://daylightscanlationcom.wordpress.com/"]
    language = "en"
    # Chapters are root-level slugs; dated links (share, info posts) are not chapters.
    chapter_link_re = r"^/[^/]+/?$"
    body_selector = "div.entry-content"

    def _download_chapter_body(self, chapter: Chapter) -> str:
        body = super()._download_chapter_body(chapter)
        body = drop_matching(body, _NAV)
        body = drop_matching(body, _BOILERPLATE)
        return drop_matching(body, _DISCORD)

    def _strip_chrome(self, body: PageSoup) -> None:
        # The comment widget (replies, "Leave a Reply" form) sits inside the body.
        for el in body.select("#comments, .wp-block-post-comments"):
            el.extract()
        super()._strip_chrome(body)

    def _chapter_href(self, href: str | Sequence[str] | None, page_url: str) -> Any:
        # Chapter 1 of some novels is linked as /?page_id=N; the template drops
        # query strings, so keep them for those links only.
        url = self.absolute_url(href or "", page_url)
        p = urlparse(url)
        if p.netloc == self._host and p.query.startswith("page_id="):
            return url
        return super()._chapter_href(href, page_url)

    def _crawl_novels(self) -> list[dict[str, Any]]:
        data = self.get_json(f"{_API}{self._host}/posts/?number=100&fields=ID,title,URL&order=ASC")
        posts = data.get("posts") or []
        if not posts or (data.get("found") or 0) > len(posts):
            raise LNException(f"Incomplete info post list from {self.home_url}")
        return [{"title": _clean_title(p["title"]), "url": p["URL"]} for p in posts]

    def get_soup(self, url: Any, **kwargs: Any) -> PageSoup:
        # read_novel fetches the info post; the template asks for it again.
        if url == self.novel_url and getattr(self, "_info", None) is not None:
            return cast(PageSoup, self._info)
        return super().get_soup(url, **kwargs)

    def _read_novel(self, novel: Novel) -> None:
        self._info: PageSoup | None = self.get_soup(self.novel_url)
        try:
            super()._read_novel(novel)
            page = self._info
            paras = _paragraphs(page)
            novel.is_adult = bool(re.search(r"\(R1[89]\)", self.novel_title))
            self.novel_title = _clean_title(self.novel_title)
            self.novel_author = _author(paras)
            self.novel_synopsis = _synopsis(paras)
            words = [a.get_text(strip=True) for a in page.select("a[rel~=category], a[rel~=tag]")]
            self.novel_tags = list(dict.fromkeys(w for w in words if not _NOT_TAG.search(w)))
            self.status = next(
                (_STATUS[w.lower()] for w in words if w.lower() in _STATUS),
                NovelStatus.unknown,
            )
        finally:
            self._info = None
