"""Fictioneer WordPress theme (many English translation-group sites).

Markers: stories at ``/story/<slug>/``, ``h1.story__identity-title``, chapter
rows ``li.chapter-group__list-item``.

- Story page: title, author (``.story__identity-meta a.author``), cover
  (``.story__thumbnail``), summary (``.story__summary``), taxonomies
  (``.tag-pill``), status (``.story__status``), rating (``_adult``/``_mature``).
- Chapter list: every chapter is in the story page HTML (folded rows are only
  hidden by CSS). Rows with ``_password`` / ``_premium`` / a lock icon are
  skipped and counted. Several ``.chapter-group`` blocks become volumes.
- Body: ``section.chapter__content .chapter-formatting``.
- Search: ``?s=<q>&post_type=fcn_story`` cards.

Subclasses set ``base_url`` / ``language`` and can override the class
attributes below or the hooks. Set ``byline_is_translator`` where the theme's
byline is the uploader/translation group rather than the author.
"""

import logging
import re
from typing import Iterable, List, Optional
from urllib.parse import quote_plus

from ..core import (
    Chapter,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    SoupTemplate,
    parse_status,
)
from ..exceptions import LNException

logger = logging.getLogger(__name__)

_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "oneshot": NovelStatus.completed.value,
    "one-shot": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "on hiatus": NovelStatus.hiatus.value,
}
_LOCKED_ROW = re.compile(r"(^|\s)_(password|premium|private)(\s|$)")
_UNRELEASED_ROW = re.compile(r"(^|\s)_(scheduled|future|draft)(\s|$)")
_AUTHOR_LINE = re.compile(
    r"^\s*(?:Original\s+)?Author\s*[:：]\s*(.+)$", re.IGNORECASE | re.MULTILINE
)
_STORY_LABELS = {"story", "stories", "novel", "novels"}
_IMAGE_ATTRS = ("data-lazy-src", "data-src", "data-original", "_src", "src")


def _unique(values: Iterable[str]) -> List[str]:
    result: List[str] = []
    for value in values:
        if value and value not in result:
            result.append(value)
    return result


def _image_src(tag: PageSoup) -> str:
    for attr in _IMAGE_ATTRS:
        value = str(tag.get(attr) or "").strip()
        if value and not value.startswith("data:"):
            return value
    return ""


class FictioneerTemplate(SoupTemplate):
    is_template = True
    can_search = True

    #: the story-list card markup is the REST card variant
    rest_story_catalog = False
    #: the WordPress account byline is the translator, not the author
    byline_is_translator = False
    #: raw copy of the story summary HTML, before the cleaner edits it
    summary_html = ""

    novel_title_selector = "h1.story__identity-title, .story__identity h1, article.story h1"
    novel_cover_selector = ".story__thumbnail a[href], .story__thumbnail img"
    novel_author_selector = ".story__identity-meta a.author"
    novel_tags_selector = (
        ".story__taxonomies a.tag-pill, .story__tags-and-warnings a.tag-pill, .tag-group a.tag-pill"
    )
    novel_synopsis_selector = ".story__summary"
    novel_status_selector = ".story__status"
    novel_genres_selector = ".story__taxonomies a._taxonomy-genre, .tag-group a._taxonomy-genre"
    novel_alt_titles_selector = ""
    novel_translators_selector = ""
    novel_editors_selector = ""

    chapter_body_selector = (
        "section.chapter__content .chapter-formatting, "
        "#chapter-content .chapter-formatting, section.chapter__content"
    )

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            [
                ".chapter__actions",
                ".chapter-nav",
                ".eoc-chapter-groups",
                ".chapter__footnotes",
                ".paragraph-tools",
                ".sharedaddy",
                ".wp-block-buttons",
                ".hidden",
            ]
        )

    def image_url(self, tag: PageSoup) -> str:
        src = _image_src(tag)
        return self.absolute_url(src) if src else ""

    # -- search ---------------------------------------------------------- #

    def build_search_url(self, query: str) -> str:
        origin = self.scraper.origin.rstrip("/")
        return f"{origin}/?s={quote_plus(query)}&post_type=fcn_story"

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(self.build_search_url(query))
        return self._search_cards(soup)[:50]

    def _search_cards(self, soup: PageSoup) -> List[SearchResult]:
        # sidebars (featured stories) reuse the card markup: read the main column first
        for scope in soup.select("main, #main, .main__content"):
            cards = self.parse_cards(scope)
            if cards:
                return cards
        return self.parse_cards(soup)

    def _card_selector(self) -> str:
        if self.rest_story_catalog:
            return "li[id^='story-card-']"
        return "li.card, .card-list > li"

    def parse_card(self, card: PageSoup) -> Optional[SearchResult]:
        a = card.select_one(".card__title a[href]")
        if not a:
            return None
        info = []
        chapters = card.select_one(".card__footer-chapters")
        if chapters:
            info.append(chapters.get_text(" ", strip=True) + " chapters")
        status = card.select("span.card__footer-status")
        if status:
            info.append(status[-1].get_text(" ", strip=True))
        img = card.select_one(".card__image img")
        cover = self.image_url(img) if img else ""
        return SearchResult(
            title=a.get_text(" ", strip=True),
            url=self.absolute_url(a["href"]),
            info=" | ".join(i for i in info if i),
            cover=cover or None,
        )

    def parse_cards(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        for card in soup.select(self._card_selector()):
            label = None if self.rest_story_catalog else card.select_one(".card__label")
            if label and label.get_text(strip=True).lower() not in _STORY_LABELS:
                continue
            res = self.parse_card(card)
            if res:
                results.append(res)
        return results

    # -- novel metadata -------------------------------------------------- #

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        self.summary_html = ""
        return super().get_novel_soup(novel)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one(self.novel_title_selector)
        if not title:
            raise LNException(f"Not a Fictioneer story page: {novel.url}")
        novel.title = title.get_text(" ", strip=True)

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one(self.novel_cover_selector)
        if cover:
            if cover.name == "a":
                href = cover.get("href")
                if href:
                    novel.cover_url = self.absolute_url(href)
            else:
                novel.cover_url = self.image_url(cover)
        if not novel.cover_url:
            og = soup.select_one('meta[property="og:image"]')
            if og and og.get("content"):
                novel.cover_url = self.absolute_url(og["content"])

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        if self.byline_is_translator:
            return
        authors = [a.get_text(" ", strip=True) for a in soup.select(self.novel_author_selector)]
        novel.author = ", ".join(_unique(a for a in authors if a))

    def _parse_pills(self, soup: PageSoup, selector: str) -> List[str]:
        pills: List[str] = []
        for pill in soup.select(selector):
            classes = set(str(pill.get("class") or "").split())
            if "_fandom" in classes:
                continue
            text = pill.get_text(" ", strip=True)
            if text and text.lower() not in _STATUS and text not in pills:
                pills.append(text)
        return pills

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = self._parse_pills(soup, self.novel_tags_selector)

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        if not self.novel_genres_selector:
            return
        genres = self._parse_pills(soup, self.novel_genres_selector)
        novel.genres = genres
        novel.tags = [tag for tag in novel.tags if tag not in genres]

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        summary = soup.select_one(self.novel_synopsis_selector)
        if not summary:
            return
        self.summary_html = str(summary)
        summary_text = summary.get_text("\n", strip=True)
        novel.synopsis = self.cleaner.extract_contents(summary)
        # translation groups often post under their own account and put the
        # real author in the blurb
        match = _AUTHOR_LINE.search(summary_text)
        if match:
            novel.author = match.group(1).strip()

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        if not self.novel_status_selector:
            return
        status = soup.select_one(self.novel_status_selector)
        if not status:
            return
        label = status.get_text(" ", strip=True)
        novel.status = parse_status(label) or _STATUS.get(label.lower())

    def parse_translators(self, soup: PageSoup, novel: Novel) -> None:
        if not self.novel_translators_selector and not self.byline_is_translator:
            return
        translators: List[str] = []
        if self.novel_translators_selector:
            translators.extend(
                a.get_text(" ", strip=True) for a in soup.select(self.novel_translators_selector)
            )
        if self.byline_is_translator:
            translators.extend(
                a.get_text(" ", strip=True) for a in soup.select(self.novel_author_selector)
            )
        novel.translators = _unique(translators)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        for rating in soup.select(
            ".story__header .rating-letter-label, "
            ".story__rating, "
            ".story__identity .rating-letter-label"
        ):
            classes = set(str(rating.get("class") or "").split())
            tooltip = str(rating.get("data-tooltip") or "").lower()
            text = rating.get_text(" ", strip=True).lower()
            if (
                {"_adult", "_mature"} & classes
                or tooltip in ("adult", "mature")
                or text in ("adult", "mature")
            ):
                novel.is_adult = True

    # -- chapters -------------------------------------------------------- #

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        self.parse_chapter_groups(soup, novel)

    def parse_chapter_groups(self, soup: PageSoup, novel: Novel) -> None:
        groups = soup.select(".chapter-group")
        multi = len(groups) > 1
        seen = set()
        locked = 0
        for group in groups or [soup]:
            vol_id = len(novel.volumes) + 1
            used = False
            for li in group.select("li.chapter-group__list-item"):
                classes = str(li.get("class") or "")
                if "_folding-toggle" in classes or _UNRELEASED_ROW.search(classes):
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
                if not used:
                    name_tag = group.select_one(".chapter-group__name")
                    name = name_tag.get_text(" ", strip=True) if (name_tag and multi) else ""
                    novel.add_volume(id=vol_id, title=name)
                    used = True
                novel.add_chapter(
                    id=len(novel.chapters) + 1,
                    title=a.get_text(" ", strip=True),
                    url=url,
                    volume=vol_id,
                )
        if len(novel.volumes) == 1:
            novel.volumes[0].title = ""
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)

    def download_chapter(self, chapter: Chapter) -> None:
        url = self.build_chapter_url(chapter)
        soup = self.scraper.get_soup(url)
        if soup.select_one("form.post-password-form"):
            raise LNException(
                f"Password-protected chapter (password form, not downloadable): {chapter.url}"
            )
        body = soup.select_one(self.chapter_body_selector)
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        self.parse_chapter_body(body, chapter)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.body = self.cleaner.extract_contents(soup)
