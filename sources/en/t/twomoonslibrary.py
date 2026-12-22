"""Two Moons Library (twomoonslibrary.com) — English translations of Korean BL.

Fictioneer theme, but with its own markup in places, so the story-page parse
hooks are overridden:

- Stories live at ``/stories/<slug>/`` (not ``/story/``).
- Title: ``h1.story__title`` (there is no ``story__identity-title``).
- Author: ``.story__author a``; cover: ``img.story__cover``;
  blurb: ``.story__synopsis`` (not ``.story__summary``).
- Chapters are one ``.chapter-group`` with ``li.chapter-group__heading`` rows
  ("Volume N") between the chapter rows, so volumes are read in document order.
- Each chapter row carries the title plus an ``<time>`` and a word count; only
  the ``.chapter-group__list-item-title`` text is used as the chapter title.

The synopsis's labelled metadata (``Background/Genre:``, ``Work Keywords:``,
setting/keyword sections, update schedule) repeats the tags and is dropped; a
label inside a blurb paragraph cuts that paragraph from the label on. Character
profiles and the blurb stay.
"""

import logging
import re
from typing import List, Optional

from lncrawl.core import Novel, PageSoup, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.fictioneer import FictioneerTemplate

logger = logging.getLogger(__name__)

_LOCKED_ROW = re.compile(r"(^|\s)_(password|premium|private)(\s|$)")
_UNRELEASED_ROW = re.compile(r"(^|\s)_(scheduled|future|draft)(\s|$)")
_META_LABEL = re.compile(r"background|genre|setting|keyword", re.IGNORECASE)
# a block that opens with a metadata label: "Work Keywords: ...", "• Genre: ..."
_BLOCK_LABEL = re.compile(
    r"^[^\w]*(?:background|genre|keywords?|setting)[^:]{0,40}:", re.IGNORECASE
)
_SCHEDULE = re.compile(r"^[^\w]*(?:update|release) schedule", re.IGNORECASE)
_STORY_HREF = re.compile(r"/stories/[^/?#]+/?$")
# country-of-origin labels that the site files under genre taxonomy (e.g. KR)
_ORIGIN_TAGS = {"kr", "cn", "jp", "tw"}
# zero-width and word-joiner characters the site inserts into some titles
_INVISIBLE = re.compile(r"[\u200b-‍⁠-⁤﻿]")


class TwoMoonsLibraryCrawler(FictioneerTemplate):
    base_url = ["https://twomoonslibrary.com/"]
    language = "en"

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        soup = super().get_novel_soup(novel)
        # Private stories redirect anonymous requests to the WordPress login page.
        if soup.select_one("form#loginform"):
            raise LNException(
                f"Private story: requires login (not readable anonymously): {novel.url}"
            )
        return soup

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one("h1.story__title")
        if not title:
            raise LNException(f"Not a Two Moons Library story page: {novel.url}")
        novel.title = title.get_text(" ", strip=True)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        authors = [a.get_text(" ", strip=True) for a in soup.select(".story__author a")]
        novel.author = ", ".join(dict.fromkeys(a for a in authors if a))

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one("img.story__cover")
        if cover:
            novel.cover_url = self.image_url(cover)
        if not novel.cover_url:
            og = soup.select_one('meta[property="og:image"]')
            if og and og.get("content"):
                novel.cover_url = self.absolute_url(og["content"])

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        synopsis = soup.select_one(".story__synopsis")
        if synopsis:
            self.summary_html = str(synopsis)
            novel.synopsis = self._synopsis_html(synopsis)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = list(
            dict.fromkeys(
                a.get_text(" ", strip=True)
                for a in soup.select(".story-tags a")
                if a.get_text(strip=True) and a.get_text(strip=True).lower() not in _ORIGIN_TAGS
            )
        )

    def search(self, query: str) -> List[SearchResult]:
        # The search page is a grid of ``a.cover-card`` links to stories and
        # chapters mixed together; keep only the story links of the first page.
        soup = self.scraper.get_soup(self.build_search_url(query))
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select("a.cover-card[href]"):
            if not _STORY_HREF.search(str(a["href"])):
                continue
            url = self.absolute_url(a["href"])
            if url in seen:
                continue
            seen.add(url)
            title_el = a.select_one(".cover-card__title")
            title = (title_el or a).get_text(" ", strip=True)
            results.append(SearchResult(title=title, url=url, info="", cover=None))
        return results[:50]

    # -- helpers ------------------------------------------------------- #

    def _synopsis_html(self, container: PageSoup) -> str:
        """Blurb without the keyword/setting blocks and the update schedule."""
        root = self.scraper.make_soup(str(container)).select_one(".story__synopsis") or container
        # the blurb sits in div.story__content; flatten it so headings are siblings
        for wrap in root.select("div.story__content"):
            if wrap.tag is not None:
                wrap.tag.unwrap()
        drop = False
        for el in list(root.children):
            if not el:
                continue
            text = el.get_text(" ", strip=True)
            if el.name in ("h1", "h2", "h3", "h4", "h5", "h6"):
                label = text.strip(" ❣︎:").lower()
                drop = bool(_META_LABEL.search(label))
                if drop or label == "synopsis":
                    el.decompose()
                continue
            if drop:
                el.decompose()
                continue
            if _SCHEDULE.match(text) or _BLOCK_LABEL.match(text):
                el.decompose()
                continue
            label_tag = next(
                (
                    s
                    for s in el.select("strong, b")
                    if s.get_text(" ", strip=True).endswith(":")
                    and _META_LABEL.search(s.get_text(" ", strip=True))
                ),
                None,
            )
            if label_tag is None:
                continue
            if text.startswith(label_tag.get_text(" ", strip=True)):
                el.decompose()
                continue
            # label inside a blurb paragraph: cut from the label to the end
            label_node = label_tag.tag
            if label_node is not None:
                for node in [label_node, *list(label_node.next_siblings)]:
                    node.extract()
            el_tag = el.tag
            if el_tag is not None:
                while el_tag.contents:
                    last = el_tag.contents[-1]
                    if getattr(last, "name", None) == "br" or not str(last).strip():
                        last.extract()
                    else:
                        break
        return self.cleaner.extract_contents(root)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        self.parse_volumes(soup, novel)

    def parse_volumes(self, soup: PageSoup, novel: Novel) -> None:
        """Walk the chapter list in document order; each "Volume N" heading opens a volume."""
        heading_title: Optional[str] = None
        need_volume = True
        seen = set()
        locked = 0
        current_vol: Optional[int] = None

        for li in soup.select(
            ".chapter-group li.chapter-group__heading, .chapter-group li.chapter-group__list-item"
        ):
            classes = str(li.get("class") or "")
            if "chapter-group__heading" in classes.split():
                heading_title = li.get_text(" ", strip=True)
                need_volume = True
                continue

            if _UNRELEASED_ROW.search(classes):
                continue
            a = li.select_one("a.chapter-group__list-item-link[href]")
            if not a:
                continue
            if _LOCKED_ROW.search(classes) or li.select_one(".fa-lock"):
                locked += 1
                continue
            url = self.absolute_url(a["href"])
            if url in seen:
                continue
            seen.add(url)

            if need_volume or current_vol is None:
                current_vol = len(novel.volumes) + 1
                novel.add_volume(id=current_vol, title=heading_title or "")
                need_volume = False

            title_el = a.select_one(".chapter-group__list-item-title")
            title = _INVISIBLE.sub("", (title_el or a).get_text(" ", strip=True))
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                title=title,
                url=url,
                volume=current_vol,
            )

        if len(novel.volumes) == 1:
            novel.volumes[0].title = ""
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
