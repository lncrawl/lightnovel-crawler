"""heartsinhanzi.com (Hearts in Hanzi) — Madara translation-group site, custom child theme."""

import logging
import re
from typing import Dict, List, Optional, Tuple

from lncrawl.core import Novel, NovelStatus, PageSoup
from lncrawl.exceptions import LNException
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "on going": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "on hold": NovelStatus.hiatus.value,
    "dropped": NovelStatus.cancelled.value,
    "canceled": NovelStatus.cancelled.value,
}
_LOCK_RE = re.compile(r"(^|\s)(premium|locked|vip)(\s|$)|coin", re.IGNORECASE)
_EMPTY = {"", "updating", "n/a", "na", "-", "unknown", "none"}


class HeartsInHanziCrawler(MadaraTLTemplate):
    base_url = ["https://heartsinhanzi.com/"]
    language = "en"

    _fallback_list_soup: Optional[PageSoup] = None

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".chapter-warning"])

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".manga-main-title, .post-title h1")
        if not tag:
            raise LNException(f"Not a Madara novel page: {self.novel_url}")
        for badge in tag.select(".manga-title-badges"):
            badge.extract()
        novel.title = tag.get_text(" ", strip=True)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(
            ".synopsis-content, #tab-synopsis .summary__content, "
            ".description-summary .summary__content, .description-summary, "
            ".manga-summary, .manga-excerpt"
        )
        if not tag:
            novel.synopsis = ""
            return
        for bad in tag.select(".c-content-readmore, .content-readmore, script, style"):
            bad.decompose()
        novel.synopsis = self.cleaner.extract_contents(tag)

    @staticmethod
    def _info_values(tag: PageSoup) -> List[str]:
        links = tag.select("a")
        vals = (
            [a.get_text(" ", strip=True) for a in links]
            if links
            else re.split(r"\s*[,;/]\s*", tag.get_text(" ", strip=True))
        )
        return [v for v in dict.fromkeys(vals) if v and v.lower() not in _EMPTY]

    def _info_map(self, soup: PageSoup) -> Dict[str, List[str]]:
        rows: Dict[str, List[str]] = {}
        for row in soup.select(".manga-info-table .info-row"):
            label = row.select_one(".info-label")
            value = row.select_one(".info-value")
            if not label or not value:
                continue
            key = label.get_text(" ", strip=True).rstrip(":").strip().lower()
            rows.setdefault(key, self._info_values(value))
        return rows

    def _info_field(self, soup: PageSoup, *prefixes: str) -> List[str]:
        for key, values in self._info_map(soup).items():
            if key.startswith(tuple(prefixes)):
                return values
        return []

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        authors = self._info_field(soup, "author")
        if authors:
            novel.author = ", ".join(authors)

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        alts = self._info_field(soup, "alternative")
        if alts:
            novel.alternative_titles = alts

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        novel.genres = self._info_field(soup, "genre")

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = self._info_field(soup, "tag")

    def parse_translators(self, soup: PageSoup, novel: Novel) -> None:
        translators = self._info_field(soup, "translator", "team")
        if translators:
            novel.translators = translators

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        badge = soup.select_one(".manga-status-badge")
        if badge:
            word = badge.get_text(" ", strip=True).lower()
            novel.status = _STATUS.get(word, NovelStatus.unknown.value)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        types = self._info_field(soup, "type")
        if types:
            novel.edition = ", ".join(types)

    def fetch_chapter_list_soup(self, soup: PageSoup) -> PageSoup:
        if self._fallback_list_soup is not None:
            return self._fallback_list_soup
        clean = self.novel_url.split("?")[0].rstrip("/")
        try:
            res = self.scraper.submit_form(f"{clean}/ajax/chapters/")
            ajax = self.scraper.make_soup(res)
            if ajax.select_one(".chapter-row, li.wp-manga-chapter"):
                return ajax
        except Exception as e:
            logger.debug("ajax/chapters failed: %s", e)
        holder = soup.select_one("#manga-chapters-holder[data-id]")
        if holder:
            res = self.scraper.submit_form(
                f"{self.scraper.origin}wp-admin/admin-ajax.php",
                data={"action": "manga_get_chapters", "manga": holder["data-id"]},
            )
            return self.scraper.make_soup(res)
        return soup

    def parse_madara_chapters(self, soup: PageSoup, novel: Novel) -> None:
        lst = self.fetch_chapter_list_soup(soup)
        rows = lst.select(".chapter-row")
        if not rows:
            self._fallback_list_soup = lst
            try:
                super().parse_madara_chapters(soup, novel)
            finally:
                self._fallback_list_soup = None
            return
        entries: List[Tuple[str, str]] = []
        locked = 0
        for row in rows:
            a = row.select_one("a[href]")
            href = a.get("href").strip() if a else ""
            if not a or not href or href in ("", "#"):
                locked += 1
                continue
            classes = row.get("class")
            if _LOCK_RE.search(classes) or row.select_one(".fa-lock, .icon-lock"):
                locked += 1
                continue
            title = a.get_text(" ", strip=True)
            vol_tag = row.select_one(".col-vol")
            label = vol_tag.get_text(" ", strip=True) if vol_tag else ""
            if label and not title.lower().startswith("chapter"):
                title = f"{label} - {title}" if title else label
            entries.append((title, self.absolute_url(href)))
        entries.reverse()
        seen = set()
        if entries:
            novel.add_volume(id=1, title="")
        for title, url in entries:
            if url in seen:
                continue
            seen.add(url)
            novel.add_chapter(id=len(novel.chapters) + 1, title=title, url=url, volume=1)
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
