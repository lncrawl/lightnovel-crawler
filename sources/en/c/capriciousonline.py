"""Capricious — WordPress.com blog (theme "pub") with fan translations of Korean novels.

Route: WPComHTMLTemplate (HTML only, no REST). Novels are the series listed on
/series/ (cards and the Series menu). A series is a novel when its page has
chapter posts: the table of contents is the chapter list, and the cover block
gives the title, author, status and blurb. A chapter whose body is a DMCA
takedown notice is skipped as a locked chapter.
"""

from __future__ import annotations

import re
from typing import Any

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcom_html import WPComHTMLTemplate

_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.cancelled,
}
_STATUS_RE = re.compile(r"\s*\(({})\)\s*".format("|".join(_STATUS)), re.IGNORECASE)
# Label variants seen on the covers, including typos: "Authore", "A uthor".
_AUTHOR_LABEL = r"(?:auth(?:or|ore)?|a\s?uth(?:or|ore)?)"
# A removed chapter's body is a short notice; the phrase alone is also prose in some chapters.
_DMCA_RE = re.compile(r"disabled on .{0,40} as a result of a DMCA takedown notice")
_DMCA_MAX_LEN = 500
_AUTHOR_RE = re.compile(rf"^{_AUTHOR_LABEL}\s*:\s*(.+)$", re.IGNORECASE)
_META_RE = re.compile(rf"^({_AUTHOR_LABEL}|artist|translator|illustrator)\s*:", re.IGNORECASE)


class CapriciousOnlineCrawler(WPComHTMLTemplate):
    base_url = ["https://capriciousonline.wordpress.com/"]
    language = "en"

    novel_index = ["https://capriciousonline.wordpress.com/series/"]
    novel_link_selector = "div.wp-block-media-text a[href], ul.sub-menu a[href]"
    # Dated posts of the table of contents; character-portrait posts are not chapters.
    chapter_link_re = r"/\d{4}/\d{2}/\d{2}/(?![^/]*portraits)[^/]+/?$"

    def _crawl_novels(self) -> list[dict[str, str]]:
        # Keep a series only when its page has chapter posts: a series whose chapters
        # are hosted elsewhere has none. The cover gives the full title (the menu gives
        # an abbreviation) -> Any -> Any.
        rows: list[Any] = []
        for row in super()._crawl_novels():
            soup = self.get_soup(row["url"])
            if not self._paged(row["url"], self._chapter_links, first_soup=soup):
                continue
            head = soup.select_one("div.wp-block-cover strong")
            title = _STATUS_RE.sub("", head.get_text(" ", strip=True)).strip() if head else ""
            rows.append({"title": title or row["title"], "url": row["url"]})
        return rows

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)  # chapters, og:title, og:image, description
        soup = self.get_soup(self.novel_url)
        cover = soup.select_one("div.wp-block-cover")
        lines = [p.get_text(" ", strip=True) for p in cover.select("p")] if cover else []
        lines = [t for t in lines if t]
        status = _STATUS_RE.search(" ".join(lines))
        if status:
            self.status = _STATUS[status.group(1).lower()]
        head = cover.select_one("strong") if cover else None
        if head:
            self.novel_title = _STATUS_RE.sub("", head.get_text(" ", strip=True)).strip()
        authors = [m.group(1).strip() for t in lines for m in [_AUTHOR_RE.match(t)] if m]
        if authors:
            self.novel_author = ", ".join(authors)
        title = _STATUS_RE.sub("", self.novel_title or "").strip()
        blurb = [
            t
            for t in lines
            if _STATUS_RE.sub("", t).strip() not in ("", title) and not _META_RE.match(t)
        ]
        if blurb:
            self.novel_synopsis = "\n".join(blurb)

    def _download_chapter_body(self, chapter: Chapter) -> str:
        body = super()._download_chapter_body(chapter)
        if len(body) < _DMCA_MAX_LEN and _DMCA_RE.search(body):
            raise LNException(f"Removed under a DMCA takedown: {chapter.url}")
        return body
