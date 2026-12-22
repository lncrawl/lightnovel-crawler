"""mainichitl.com (Mainichi TL) - English translations of Japanese web novels.

WordPress with the REST API. Each novel is a post category and its chapters are
the posts in that category (``WpCategoryTemplate``). Chapter bodies come from
the REST ``content.rendered``.

The novel page is a flat ``/<slug>/`` WordPress page. Its ``div.entry-content``
holds labelled plain text: the Japanese title, ``Author :`` (the name on the
next line), ``Synopsis``, and a ``Table of contents`` of ``Episode N - title``
links. The site has no volumes, so every chapter is in one volume.

Not on the site: a cover, tags, a translator credit, a rating, and a status.
Status is implied only by which section page a novel sits on (Current,
Caught Up, Completed), so ``status`` stays unknown.

Body: the REST ``content.rendered``. Removed: the leading repeat of the novel
title, the "PREV TOC Next" button row, and any donation lines. Protected or
"Private:" posts are skipped and counted by the template.
"""

import logging
import re
from typing import Any, Dict, List

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
_LABEL_RE = re.compile(
    r"^(Chapter \d+\s*:|Table of contents|Episode \d+|Synopsis$|Author\s*:)",
    re.IGNORECASE,
)
_CONTENT_START_RE = re.compile(r"^(Chapter \d+\s*:|Table of contents|Episode \d+)", re.IGNORECASE)
_DONATE_RE = re.compile(r"ko-fi\.com|saweria\.co|patreon\.com|donate", re.IGNORECASE)
_NAV_ONLY_RE = re.compile(
    r"^(prev|previous|toc|next)(\s+(prev|previous|toc|next))*$", re.IGNORECASE
)
# Text made only of separators and nav words, used to trim the chapter ends.
_EDGE_JUNK_RE = re.compile(
    r"^(?:[\s\-–—_*•·~|]|prev|previous|toc|next|maiban)*$", re.IGNORECASE
)  # "Maiban" is the site sign-off, on every chapter


def _text(tag: PageSoup) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


class MainichiTLCrawler(WpCategoryTemplate):
    base_url = ["https://mainichitl.com/"]
    language = "en"

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        for chapter in novel.chapters:
            chapter["novel_title"] = novel.title

    # -- novel page metadata ------------------------------------------- #

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        page_url = f"{self.home_url}{cat['slug']}/"
        page = self.scraper.get_soup(page_url)
        ec = page.select_one("div.entry-content")
        if not ec:
            logger.warning("No novel text on %s", page_url)
            return
        lines = [" ".join(x.split()) for x in ec.get_text("\n").split("\n")]
        lines = [x for x in lines if x]
        novel.status = NovelStatus.unknown.value  # the site shows no status
        self._parse_labels(lines, novel)

    def _parse_labels(self, lines: List[str], novel: Novel) -> None:
        author = ""
        for i, line in enumerate(lines):
            m = re.match(r"^Author\s*:\s*(.*)$", line, re.IGNORECASE)
            if m:
                value = (m.group(1) or "").strip()
                if not value and i + 1 < len(lines):
                    value = lines[i + 1]
                if value and not _LABEL_RE.match(value):
                    author = value
                break
        if author:
            novel.author = author

        synopsis: List[str] = []
        start = next(
            (i + 1 for i, x in enumerate(lines) if re.match(r"^Synopsis$", x, re.IGNORECASE)),
            None,
        )
        for line in lines[start or len(lines) :]:
            if _LABEL_RE.match(line) or _CJK_RE.search(line):
                break
            synopsis.append(line)
        if synopsis:
            novel.synopsis = "\n".join(synopsis)

        for line in lines:
            if _CONTENT_START_RE.match(line):
                break
            if _CJK_RE.search(line) and line != author:
                novel.alternative_titles = [line]
                break

    # -- chapter body -------------------------------------------------- #

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        title = " ".join((str(chapter.get("novel_title") or "") or "").split()).lower()

        drop: List[PageSoup] = []
        for el in soup.find_all(["p", "div", "h2", "h3", "h4"]):
            t = _text(el)
            if not t:
                continue
            if len(t) < 250 and _DONATE_RE.search(t) or len(t) < 40 and _NAV_ONLY_RE.match(t):
                drop.append(el)
        seen = set()
        for el in drop:
            if id(el.tag) in seen or not el.parent:
                continue
            seen.add(id(el.tag))
            el.extract()

        head = title[:30]
        for el in soup.find_all(["p", "h1", "h2", "h3", "h4"])[:5]:
            if head and _text(el).lower().startswith(head) and len(_text(el)) < 300:
                el.extract()
                break

        self._trim_edges(soup)
        super().parse_chapter_body(soup, chapter)

    @staticmethod
    def _trim_edges(body: PageSoup) -> None:
        for side in ("first", "last"):
            while True:
                kids = [
                    k
                    for k in body.contents
                    if (isinstance(k, PageSoup) and k.name) or (isinstance(k, str) and k.strip())
                ]
                if not kids:
                    break
                edge = kids[0] if side == "first" else kids[-1]
                if isinstance(edge, PageSoup):
                    text = _text(edge)
                    is_hr = edge.name == "hr"
                else:
                    text = edge.strip()
                    is_hr = False
                if is_hr or _EDGE_JUNK_RE.match(text):
                    if isinstance(edge, PageSoup):
                        edge.extract()
                    else:
                        edge_parent = body.tag
                        if edge_parent is not None:
                            for node in list(edge_parent.contents):
                                if isinstance(node, str) and node == edge:
                                    node.extract()
                                    break
                else:
                    break
