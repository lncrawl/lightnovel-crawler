"""Little Panda Translations (littlepandatranslations.com) — English translations
of Chinese web novels, on the Fictioneer WordPress theme.

Stories at ``/story/<slug>/``; the catalog index is ``/novels/`` (the template
default is ``/stories/``). The story-page account ("by Little Panda") is the
translation group, not the author: the summary head carries ``Original Title``,
``Author`` and the jjwxc ``Source``, which become ``alternative_titles`` /
``novel_author`` / ``original_publisher``, the account becomes ``translators``,
and the blurb is only what follows the ``Description`` label. Genres
(``.story__taxonomies``) and tags (``.story__tags-and-warnings``) are separate
pill groups and are kept apart. Rows the template marks locked
(``_premium``/``_password``/lock icon) are skipped there.

Chapter bodies carry a site-injected anti-scraping sentence ("This text is
fictional and auto-generated for anti-scraping purposes"); it is removed by
text match wherever it appears, not per novel.
"""

import html
import re
from typing import Any, List
from urllib.parse import urlparse

from bs4.element import NavigableString

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.templates.fictioneer import _STATUS, FictioneerTemplate

_ANTI_SCRAPE = re.compile(
    r"This text is fictional and auto-generated for anti-scraping purposes\.?"
)
_FIELD = re.compile(
    r"^(Original Title|Raw Title|Author|Source|Translator|Translated by|Editor|Edited by)"
    r"\s*[:：]\s*(.*)$",
    re.IGNORECASE,
)
_DESCRIPTION = re.compile(r"^Description\s*[:：]?$", re.IGNORECASE)
_ORIGINAL_LABELS = {"original title", "raw title"}
_TRANSLATOR_LABELS = {"translator", "translated by"}
_EDITOR_LABELS = {"editor", "edited by"}


def _clean(text: Any) -> str:
    return " ".join(str(text).split())


def _strip_anti_scrape(body: PageSoup) -> None:
    """Drop the site's anti-scraping sentence from a body DOM, by text match."""
    root = body.tag
    if root is not None:
        for node in list(root.find_all(string=True)):
            text = str(node)
            if not _ANTI_SCRAPE.search(text):
                continue
            new = _ANTI_SCRAPE.sub("", text)
            if new.strip():
                node.replace_with(NavigableString(new))
            else:
                node.extract()
    # sentence split across inline elements inside one paragraph, or a
    # paragraph holding nothing else: drop paragraphs whose whole text is it
    for p in list(body.find_all("p")):
        text = _clean(p.get_text(" ", strip=True))
        if text and _ANTI_SCRAPE.fullmatch(text):
            p.decompose()


class LittlePandaTranslationsCrawler(FictioneerTemplate):
    base_url = ["https://littlepandatranslations.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".ts-honeypot"])

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_summary(soup, novel)
        identity = [
            a.get_text(" ", strip=True)
            for a in soup.select(".story__identity-meta a.author")
            if a.get_text(" ", strip=True)
        ]
        summary = self._summary(soup)
        if not summary:
            return
        blurb: List[str] = []
        in_blurb = False
        fields_open = True
        author_found = False
        novel.translators = []
        novel.editors = []
        for p in summary.find_all("p"):
            text = _clean(p.get_text(" ", strip=True))
            if not text:
                continue
            if _DESCRIPTION.match(text):
                fields_open = False
                in_blurb = True
                continue
            match = _FIELD.match(text) if fields_open else None
            if match:
                label, value = match.group(1).lower(), match.group(2).strip()
                if label in _ORIGINAL_LABELS:
                    if value:
                        novel.alternative_titles.append(value)
                elif label == "author":
                    if value:
                        novel.author = value
                        author_found = True
                elif label == "source":
                    host = urlparse(value.split()[0] if value else "").hostname
                    if host:
                        novel.original_publisher = host.removeprefix("www.")
                elif label in _TRANSLATOR_LABELS and value:
                    novel.translators.append(value)
                elif label in _EDITOR_LABELS and value:
                    novel.editors.append(value)
                continue
            fields_open = False
            in_blurb = True
            blurb.append(text)
        if author_found and identity:
            merged = list(dict.fromkeys(identity + novel.translators))
            novel.translators = [t for t in merged if t != novel.author]
        novel.translators = list(dict.fromkeys(novel.translators))
        novel.editors = list(dict.fromkeys(novel.editors))
        novel.alternative_titles = list(dict.fromkeys(novel.alternative_titles))
        if in_blurb and blurb:
            novel.synopsis = "\n".join(f"<p>{html.escape(part)}</p>" for part in blurb)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)

        def pills(selector: str) -> List[str]:
            seen: List[str] = []
            for a in soup.select(selector):
                text = a.get_text(" ", strip=True)
                if text and text.lower() not in _STATUS and text not in seen:
                    seen.append(text)
            return seen

        genres = pills(".story__taxonomies a.tag-pill")
        tags = pills(".story__tags-and-warnings a.tag-pill")
        if genres or tags:
            novel.genres = genres
            novel.tags = tags

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        _strip_anti_scrape(soup)
        super().parse_chapter_body(soup, chapter)

    def _summary(self, soup: PageSoup) -> PageSoup:
        if self.summary_html:
            return self.scraper.make_soup(self.summary_html).select_one(".story__summary")
        return soup.select_one(".story__summary")
