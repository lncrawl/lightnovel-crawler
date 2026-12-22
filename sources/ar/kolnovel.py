"""kolnovel.com (Kolnovel) — Arabic MangaStream editorial theme.

The series page carries the metadata, while the chapter table is paginated
(24 rows per page, oldest first) with ``?chapter_order=oldest&chapter_page=N``.
Listing pages and chapter bodies are spaced out: bursts get the IP flagged.

Support/watermark lines and a heading repeating the chapter title are stripped
from chapter bodies.
"""

import logging
import re
from typing import List, Optional

from bs4 import BeautifulSoup

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.mangastream import MangaStreamTemplate
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)

# The chapter table is paginated, 24 rows per page, oldest first. Pages past the
# last one repeat the last page, so the walk stops on a page with no new rows.
CHAPTER_PAGE_LIMIT = 400

_STATUS = {
    "مستمرة": NovelStatus.ongoing.value,
    "مكتملة": NovelStatus.completed.value,
    "متوقفة": NovelStatus.hiatus.value,
    "معلقة": NovelStatus.hiatus.value,
}

# Volume label of the rows that are not inside a volume.
NO_VOLUME_LABELS = {"", "الفصول"}

# Title slot that only repeats the chapter number ("الفصل 6", "631").
NUMBER_LABEL = re.compile(r"(?:الفصل|فصل)?\s*\d+")

# Site and support lines the aggregator or translator adds after the story.
WATERMARK_TEXTS = (
    "تابع موقع ملوك الروايات",
    "هذا الفصل تم دعمه",
    "موقع الدعم",
    "لدعمنا على",
    "عن طريق رابط الدعم",
    "paypal.me",
    "getsurlpro.com",
)
WATERMARK_MAX_LENGTH = 300
# Empty paragraphs and separator lines ("****", "____").
SEPARATOR = re.compile(r"^[\s*_\-=~]*$")


def _clean(text: str) -> str:
    return " ".join(str(text or "").split())


def _is_name(text: str) -> bool:
    """A real chapter name: has letters and is not just a chapter number."""
    return any(c.isalpha() for c in text) and not NUMBER_LABEL.fullmatch(text)


def _strip_watermarks(html: str, title: str) -> str:
    """Drop the support block at the end of a body and a heading repeating the title.

    Only a run of short support paragraphs at the very end is removed; the first
    paragraph is dropped only when it is the chapter number followed by its title.
    """
    soup = BeautifulSoup(html, "html.parser")
    paras = soup.find_all("p")
    texts = [_clean(p.get_text(" ", strip=True)) for p in paras]

    cut = None
    for i in range(len(paras) - 1, -1, -1):
        text = texts[i]
        if SEPARATOR.match(text):
            continue
        if len(text) < WATERMARK_MAX_LENGTH and any(w in text for w in WATERMARK_TEXTS):
            cut = i
            continue
        break
    if cut is not None:
        while cut > 0 and SEPARATOR.match(texts[cut - 1]):
            cut -= 1
    drop = set(range(cut, len(paras))) if cut is not None else set()

    if title:
        heading = re.compile(rf"\d+\s*[-–—:.]?\s*{re.escape(title)}")
        first = next((i for i, text in enumerate(texts) if text), None)
        if first is not None and heading.fullmatch(texts[first]):
            drop.add(first)

    return "".join(str(p) for i, p in enumerate(paras) if i not in drop)


def _unique(values) -> List[str]:
    return list(dict.fromkeys(v for v in values if v))


class Kolnovel(MangaStreamTemplate):
    has_mtl = False
    has_manga = False
    can_search = True
    request_rate_limit = 1
    base_url = ["https://kolnovel.com/"]

    search_item_list_selector = "article.kol-search__item"

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        link = require(soup.select_one("h3 a"), "search result link")
        meta = soup.select_one(".kol-search__meta")
        info = (
            " · ".join(span.get_text(" ", strip=True) for span in meta.find_all("span"))
            if meta
            else ""
        )
        return SearchResult(
            title=link.text,
            url=self.absolute_url(link.get("href")),
            info=info,
            cover=self.image_url(soup.select_one("img")),
        )

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one("h1.kol-series-editorial__title")
        if not title:
            raise LNException("No novel title")
        novel.title = _clean(title.get_text(" ", strip=True))

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        novel.cover_url = self.image_url(soup.select_one(".kol-series-editorial__cover img"))

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        names = _unique(
            _clean(a.get_text(" ", strip=True))
            for a in soup.select(".kol-series-editorial__byline a[href*='/writer/']")
        )
        if names:
            novel.author = ", ".join(names)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = []

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        # The "النوع" facts (web novel, korean...) are type labels, not genres.
        novel.genres = _unique(
            _clean(a.get_text(" ", strip=True))
            for a in soup.select(".kol-series-editorial__genres a[href*='/genre/']")
        )

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        # The synopsis preview is complete; the "read full" button is outside it.
        prose = soup.select_one(".kol-series-editorial__synopsis .kol-series-editorial__prose")
        novel.synopsis = self.cleaner.extract_contents(prose) if prose else ""

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        alt = soup.select_one(".kol-series-editorial__alt-title")
        if not alt:
            return
        alts = _unique(_clean(part) for part in alt.get_text(" ", strip=True).split(","))
        if alts:
            novel.alternative_titles = alts

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        value = soup.select_one(".kol-series-editorial__quick-fact--status dd")
        label = _clean(value.get_text(" ", strip=True)) if value else ""
        novel.status = _STATUS.get(label, NovelStatus.unknown.value)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        novel.is_rtl = True

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        rows = self._fetch_chapter_rows(novel.url)
        current_label = None
        volumes: List[Volume] = []
        for li in rows:
            label = self._volume_label(li)
            if label != current_label:
                current_label = label
                if label is not None:
                    volumes.append(novel.add_volume(title=label))
            link = li.select_one("a[href]")
            if not link:
                continue
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                url=self.absolute_url(link.get("href")),
                title=self._chapter_title(li),
                volume=volumes[-1].id if label is not None else None,
            )
        if not novel.chapters:
            logger.warning("No chapters found for %s", self.novel_url)

    def _fetch_chapter_rows(self, novel_url: str) -> List[PageSoup]:
        """Every chapter row of the table, oldest first, without duplicates."""
        base = novel_url.split("?")[0].rstrip("/") + "/"
        rows: List[PageSoup] = []
        seen = set()
        for page in range(1, CHAPTER_PAGE_LIMIT + 1):
            soup = self.scraper.get_soup(f"{base}?chapter_order=oldest&chapter_page={page}")
            new_rows = 0
            for li in soup.select("li.kol-series-chapter"):
                link = li.select_one("a[href]")
                if not link:
                    continue
                url = self.absolute_url(link.get("href"))
                if url in seen:
                    continue
                seen.add(url)
                rows.append(li)
                new_rows += 1
            if not new_rows:
                break
        else:
            logger.warning(
                "Chapter list stopped at page cap (%d) for %s",
                CHAPTER_PAGE_LIMIT,
                self.novel_url,
            )
        return rows

    @staticmethod
    def _volume_label(li: PageSoup) -> Optional[str]:
        tag = li.select_one(".kol-series-chapter__volume")
        label = _clean(tag.get_text(" ", strip=True)) if tag else ""
        return None if label in NO_VOLUME_LABELS else label

    def _chapter_title(self, li: PageSoup) -> str:
        copy = li.select_one("[data-kol-chapter-title]")
        title = _clean(copy.get_text(" ", strip=True)) if copy else ""
        if _is_name(title):
            return title
        # No name in the title slot ("—", "631"): a special chapter can carry its
        # name in the number slot instead ("الرحمة والموت").
        number = li.select_one(".kol-series-chapter__number")
        label = _clean(str(number.get("data-kol-chapter-number") or "")) if number else ""
        return label if _is_name(label) else ""

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        super().parse_chapter_body(soup, chapter)
        chapter.body = _strip_watermarks(chapter.body or "", chapter.title)
