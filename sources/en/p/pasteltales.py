"""pasteltales.com (Pastel Tales) — Madara translation-group site, many 18+."""

import logging
import re
from typing import List

from lncrawl.core import Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

_TYPE_LABEL = re.compile(
    r"^(free to read|web ?novels?|light novels?|novels?)(\s+(cn|kr|jp|en))?$",
    re.IGNORECASE,
)
_RATING = re.compile(r"^(r-?1[89]|18\+)$", re.IGNORECASE)
_PROMO_TEXT = r"(?i:\bko-?fi\b|support (?:me|us) on (?:patreon|ko-?fi)|buy me a coffee)"
_PROTECTED = re.compile(r"^protected:\s*", re.IGNORECASE)
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


class PasteltalesCrawler(MadaraTLTemplate):
    base_url = ["https://pasteltales.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(["a[href*='ko-fi.com']"])
        self.cleaner.bad_tag_text_pairs.update({"p": _PROMO_TEXT})

    def parse_translators(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_translators(soup, novel)
        if not novel.translators:
            novel.translators = [
                a.get_text(" ", strip=True)
                for a in soup.select(".manga-authors a")
                if a.get_text(strip=True)
            ]

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_status(soup, novel)
        if not novel.status:
            for badge in soup.select(".manga-title-badges"):
                word = badge.get_text(" ", strip=True).lower()
                if word in _STATUS:
                    novel.status = _STATUS[word]
                    break

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        novel.tags = [t for t in novel.tags if not _TYPE_LABEL.match(t) and not _RATING.match(t)]
        novel.genres = [
            t for t in novel.genres if not _TYPE_LABEL.match(t) and not _RATING.match(t)
        ]

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(
            ".description-summary .summary__content, .description-summary, "
            ".summary__content, .manga-summary, .manga-excerpt"
        )
        if not tag:
            novel.synopsis = ""
            return
        for bad in tag.select(".c-content-readmore, .content-readmore, script, style"):
            bad.decompose()
        novel.synopsis = self.cleaner.extract_contents(tag)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        title = novel.title or ""
        if _PROTECTED.match(title):
            novel.title = _PROTECTED.sub("", title).strip()
            locked = len(novel.chapters)
            novel.chapters = []
            logger.info(
                "%d locked (password-protected) chapter(s) of %s",
                locked,
                self.novel_url,
            )

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        a = soup.select_one(".post-title h3 a, .post-title h2 a, .post-title a")
        if not a:
            raise LNException("search result link")
        parts: List[str] = []
        latest = soup.select_one(".latest-chap .chapter a")
        if latest:
            parts.append(latest.get_text(" ", strip=True))
        votes = soup.select_one(".rating .total_votes")
        if votes:
            parts.append(f"Rating: {votes.get_text(' ', strip=True)}")
        return SearchResult(
            title=a.get_text(" ", strip=True),
            url=self.absolute_url(a.get("href")),
            info=" | ".join(parts),
            cover=self.image_url(soup.select_one(".tab-thumb img")),
        )
