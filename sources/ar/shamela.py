"""Shamela (shamela.ws) — classic Arabic library (المكتبة الشاملة)."""

import logging
import re
from typing import Dict

from lncrawl.core import Novel, NovelStatus, PageSoup, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

BOOK_ID_RE = re.compile(r"/book/(\d+)")
PAREN_RE = re.compile(r"\s*[(（\[][^)）\]]*[)）\]]")
EDITOR_SPLIT_RE = re.compile(r"\s+-\s+|،")
EDITOR_LABELS = ("المحقق", "اعتنى به", "دراسة وتحقيق")
CARD_HEADING_RE = re.compile("بطاقة الكتاب")


class ShamelaCrawler(SoupTemplate):
    base_url = "https://shamela.ws/"
    language = "ar"

    novel_status_selector = ""
    novel_title_selector = "section.page-header h1"
    novel_synopsis_selector = ""
    chapter_body_selector = "div.nass[data-page-id]"

    @staticmethod
    def _card_fields(soup: PageSoup) -> Dict[str, str]:
        heading = soup.find("h3", string=CARD_HEADING_RE)
        if not heading or not heading.tag:
            return {}
        card = PageSoup(heading.tag.find_next_sibling("div"))
        if not card:
            return {}
        for br in card.find_all("br"):
            br.replace_with("\n")
        fields: Dict[str, str] = {}
        for line in card.get_text(separator="", strip=False).splitlines():
            label, sep, value = line.partition(":")
            if sep and value.strip():
                fields.setdefault(label.strip(), value.strip())
        return fields

    def _last_page_id(self, book_id: str) -> int:
        base = self.scraper.origin.rstrip("/")
        reader = self.scraper.get_soup(f"{base}/book/{book_id}/1")
        for anchor in reader.select("a.btn-3d"):
            if anchor.get_text(strip=True) == ">>":
                match = re.search(r"/book/\d+/(\d+)", str(anchor.get("href") or ""))
                if match:
                    return int(match.group(1))
        ids = [int(x) for x in re.findall(rf"/book/{book_id}/(\d+)", str(reader))]
        return max(ids) if ids else 1

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        fields = self._card_fields(soup)
        novel.title = fields.get("الكتاب", "")
        if not novel.title:
            heading = soup.select_one(self.novel_title_selector)
            if heading:
                novel.title = heading.text

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        fields = self._card_fields(soup)
        novel.author = PAREN_RE.sub("", fields.get("المؤلف", "")).strip()

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        novel.synopsis = ""

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        fields = self._card_fields(soup)
        novel.editors = [
            name.strip()
            for label in EDITOR_LABELS
            for name in EDITOR_SPLIT_RE.split(fields.get(label, ""))
            if name.strip()
        ]
        novel.original_publisher = fields.get("الناشر", "")
        novel.status = NovelStatus.completed.value
        novel.is_rtl = True

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        crumb = soup.select_one('ol.breadcrumb a[href*="/category/"]')
        if crumb:
            novel.genres = [crumb.get_text(" ", strip=True)]

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        match = BOOK_ID_RE.search(self.absolute_url(novel.url))
        if not match:
            raise LNException(f"Not a Shamela book URL: {novel.url}")
        book_id = match.group(1)
        volume = novel.add_volume(title="Volume 1")
        base = self.scraper.origin.rstrip("/")
        last_id = self._last_page_id(book_id)
        for page_id in range(1, last_id + 1):
            novel.add_chapter(
                id=page_id,
                volume=volume.id,
                title=f"الصفحة {page_id}",
                url=f"{base}/book/{book_id}/{page_id}",
            )
        logger.info("Found %d pages for %s", len(novel.chapters), novel.title)
