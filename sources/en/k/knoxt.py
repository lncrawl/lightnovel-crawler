"""KnoxT - Novel and Translations (knoxt.space).

WordPress site on the MangaStream theme. Search, novel pages and chapter
lists use the template defaults. Novels are listed at /series/ (20 per page).
Chapters are newest-first in .eplister. Translators' human-edited chapters are
hosted here; the site's recruitment page says it accepts "edited MTL or
translations" and rejects pure MTL, so MTL is not flagged per novel.
"""

import logging

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.templates.mangastream import MangaStreamTemplate
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)

# In-page ad slot the site puts into every chapter body.
_AD_IMAGE = "In-pageMediumRectangle"


class KnoxtCrawler(MangaStreamTemplate):
    has_mtl = False
    has_manga = False
    can_search = True
    base_url = ["https://knoxt.space/"]

    _novel_title = ""

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update({f'img[src*="{_AD_IMAGE}"]'})

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_title(soup, novel)
        self._novel_title = novel.title

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        # The blurb is the paragraphs after the "Synopsis:" label, up to the
        # "~~~" separator; the lines after it are site notes, not synopsis.
        content = soup.select_one(".entry-content")
        if not content:
            novel.synopsis = ""
            return
        parts = []
        for p in content.find_all("p", recursive=False):
            text = p.get_text(" ", strip=True)
            if text.startswith("~~~"):
                break
            if text and text.lower() != "synopsis:":
                parts.append(str(p))
        wrapper = self.scraper.make_soup(f"<div>{''.join(parts)}</div>").select_one("div")
        novel.synopsis = self.cleaner.extract_contents(wrapper)

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_status(soup, novel)
        # The status is a "Status: Ongoing" span in the .spe details block.
        for span in soup.select(".spe span"):
            text = span.get_text(" ", strip=True)
            if not text.lower().startswith("status:"):
                continue
            value = text.split(":", 1)[1].strip().lower()
            if "ongoing" in value:
                novel.status = NovelStatus.ongoing.value
            elif "completed" in value:
                novel.status = NovelStatus.completed.value
            elif "hiatus" in value:
                novel.status = NovelStatus.hiatus.value
            break

    def parse_chapter_item(self, soup: PageSoup, chapter_id: int) -> Chapter:
        chapter = super().parse_chapter_item(soup, chapter_id)
        # Site titles read "<novel title> chapter N"; keep only the chapter part.
        name = (self._novel_title or "").strip()
        title = chapter.title or ""
        if name and title[: len(name)].lower() == name.lower():
            rest = title[len(name) :].lstrip(" -–:|")
            if rest:
                chapter.title = rest[0].upper() + rest[1:]
        return chapter

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        # The title link in search results holds only an image, so take the
        # title from the link attribute or the headline.
        link = soup.select_one("h2 a[href]") or soup.select_one("a.tip[href]")
        link = require(link, "search result link")
        title = (str(link.get("title") or "") or link.text).strip()
        return SearchResult(
            title=title,
            url=self.absolute_url(link.get("href")),
            cover=self.image_url(soup.select_one("img")),
        )
