"""Shin Translations (shintranslations.com) — English translations, Fictioneer theme.

Hierarchy: the series index ``/series/`` (paged ``/series/page/N/``) lists
blog-style articles, one per series. Each series page (``fcn_collection``) lists
its volumes as cards; each volume page (``fcn_story``) lists its chapter rows.
One novel = one series; its volumes become the novel's volumes.

The REST ``fcn_story`` collection is not used: the HTML series/volume pages carry
everything needed, and the series pages are open to anonymous clients.

Chapter rows: a row with the lock icon or a password/premium class is skipped
and counted, never fetched. Rows that link off the site are not followed and
are counted too. Folded "Show N more" toggles are not chapters.

The volume byline is the group's WordPress account ("by Shin Team"); it is not
a real author. The author is read from the synopsis ``Author:`` line, if any.
The Jetpack subscribe footer that ends synopses and chapter bodies is removed.
"""

import logging
import re
from typing import List, Optional, Tuple
from urllib.parse import urlparse

from lncrawl.core import Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.fictioneer import FictioneerTemplate

logger = logging.getLogger(__name__)

_MAX_INDEX_PAGES = 50
_LOCKED_ROW = re.compile(r"(^|\s)_(password|premium|private)(\s|$)")
_UNRELEASED_ROW = re.compile(r"(^|\s)_(scheduled|future|draft)(\s|$)")
# the value sits on the line after "Author:" (get_text("\n")); at most one break, never a next label
_AUTHOR_LINE = re.compile(r"^[ \t]*Author:[ \t]*\n?[ \t]*(?![\w ]+:)(.+?)[ \t]*$", re.MULTILINE)
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "canceled": NovelStatus.cancelled.value,
    "cancelled": NovelStatus.cancelled.value,
}
_ADULT_RATINGS = {"adult", "mature"}
_VOL_NUM = re.compile(r"\bvol(?:ume)?\.?\s*(\d+)", re.IGNORECASE)


class ShinTranslationsCrawler(FictioneerTemplate):
    base_url = ["https://shintranslations.com/"]
    language = "en"
    has_mtl = False

    def initialize(self) -> None:
        super().initialize()
        # the Jetpack subscribe footer ends synopses and chapter bodies
        self.cleaner.bad_tag_text_pairs.update(
            {
                "p": [
                    r"Discover more from Shin Translations",
                    r"Subscribe to get the latest posts sent to your email.",
                ]
            }
        )

    # -- series index -------------------------------------------------- #

    _series_index: Optional[List[SearchResult]] = None

    def _index_series(self) -> List[SearchResult]:
        if self._series_index is not None:
            return self._series_index
        out: List[SearchResult] = []
        seen = set()
        origin = self.scraper.origin.rstrip("/")
        for page in range(1, _MAX_INDEX_PAGES + 1):
            url = f"{origin}/series/" + (f"page/{page}/" if page > 1 else "")
            try:
                soup = self.scraper.get_soup(url)
            except Exception as e:
                # 404 marks the end of the paged index; anything else is a real failure
                response = getattr(e, "response", None)
                if getattr(response, "status_code", None) == 404:
                    break
                raise
            links = soup.select("main article.post h2.post__title a[href]")
            if not links:
                break
            for a in links:
                href = self.absolute_url(a["href"])
                if href in seen:
                    continue
                seen.add(href)
                out.append(SearchResult(title=a.get_text(" ", strip=True), url=href))
        if out:
            self._series_index = out
        return out

    def search(self, query: str) -> List[SearchResult]:
        q = query.lower()
        return [r for r in self._index_series() if q in r.title.lower()][:50]

    # -- series ------------------------------------------------------- #

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one("main h1")
        if not title:
            raise LNException(f"Not a series page: {novel.url}")
        novel.title = title.get_text(" ", strip=True)

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        img = soup.select_one("main img[src]")
        if img:
            novel.cover_url = self.image_url(img)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        content = soup.select_one(".collection__content")
        if not content:
            return
        text = content.get_text("\n", strip=True)
        match = _AUTHOR_LINE.search(text)
        if match:
            novel.author = match.group(1).strip()
        footer = text.find("Discover more from")
        synopsis = text[:footer] if footer > 0 else text
        novel.synopsis = synopsis.strip()

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        for stat in soup.select("[class*=status]"):
            label = stat.get_text(" ", strip=True).lower()
            if label in _STATUS:
                novel.status = _STATUS[label]
                break

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        # the series page lists volumes newest first; read them oldest first
        cards: List[Tuple[str, str]] = []
        for card in soup.select("li.card"):
            a = card.select_one(".card__title a[href]")
            if a and "/volume/" in a["href"]:
                cards.append((a.get_text(" ", strip=True), self.absolute_url(a["href"])))
        if not cards:
            raise LNException(f"No volumes on {novel.url}")
        numbers = [_VOL_NUM.search(t) for t, _ in cards]
        matched: List[Tuple[int, str]] = []
        for number, (_, url) in zip(numbers, cards):
            if number is not None:
                matched.append((int(number.group(1)), url))
        if len(matched) == len(cards):
            matched.sort(key=lambda item: item[0])
            urls = [url for _, url in matched]
        else:
            urls = [url for _, url in cards]

        for vol_url in dict.fromkeys(urls):
            self._read_volume(vol_url, novel)

        if not novel.chapters:
            logger.warning("No free chapters: %s", novel.url)
        if len(novel.volumes) == 1:
            novel.volumes[0].title = ""

    def _read_volume(self, url: str, novel: Novel) -> None:
        soup = self.scraper.get_soup(url)
        article = soup.select_one("article[data-age-rating]")
        if article and str(article.get("data-age-rating") or "").lower() in _ADULT_RATINGS:
            novel.is_adult = True
        name = soup.select_one("h1")
        vol_title = name.get_text(" ", strip=True) if name else ""

        vol_id = len(novel.volumes) + 1
        used = False
        locked = 0
        off_site = 0
        seen = set()
        home_netloc = urlparse(self.scraper.origin).netloc
        for li in soup.select("li.chapter-group__list-item"):
            classes = str(li.get("class") or "")
            if "_folding-toggle" in classes or _UNRELEASED_ROW.search(classes):
                continue
            a = li.select_one("a.chapter-group__list-item-link[href]")
            if not a:
                continue
            if _LOCKED_ROW.search(classes) or li.select_one(".fa-lock"):
                locked += 1
                continue
            chap_url = self.absolute_url(a["href"])
            if urlparse(chap_url).netloc != home_netloc:
                off_site += 1
                continue
            if chap_url in seen:
                continue
            seen.add(chap_url)
            if not used:
                novel.add_volume(id=vol_id, title=vol_title)
                used = True
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                title=a.get_text(" ", strip=True),
                url=chap_url,
                volume=vol_id,
            )
        if locked or off_site:
            logger.info(
                "%s: skipped %d locked and %d off-site chapter row(s)",
                url,
                locked,
                off_site,
            )
