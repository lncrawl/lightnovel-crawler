# -*- coding: utf-8 -*-
import re
from typing import Any, Iterable, List, Optional

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, Volume
from lncrawl.core.models import parse_status
from lncrawl.templates.freewebnovel import FreewebnovelTemplate
from lncrawl.utils.source_tools import image_url

# The novel page lists the first 40 chapters only; the site's own paged endpoint
# (behind its "C.41 - C.80" selector) serves up to 200 per request.
_CHAPTERS_PER_REQUEST = 200


class BednovelCrawler(FreewebnovelTemplate):
    base_url = [
        "https://bednovel.com/",
    ]
    can_search = True
    novel_author_selector = (
        ".m-imgtxt .txt a[href*='/author/'], .m-imgtxt .txt a[href*='/authors/']"
    )
    novel_genres_selector = ".m-imgtxt .txt a[href*='/genre/']"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_tag_text_pairs.update(
            {
                "p": [
                    r"freewebnovel\.com",
                    r"innread\.com",
                    r"bednovel\.com",
                    r"Updates by Freewebnovel\. com",
                    r"” Search Freewebnovel\.com\. on google”\.",
                    r"\/ Please Keep reading on MYFreeWebNovel\.C0M",
                    r"please keep reading on Freewebnovel\(dot\)C0M",
                    r"Continue\_reading on Freewebnovel\.com",
                    r"Continue \-reading on Freewebnovel\.com",
                    r"\/ Please Keep reading 0n FreewebNOVEL\.C0M",
                    r"\[ Follow current novels on Freewebnovel\.com \]",
                    r"‘Freewebnovel\.com\*’",
                    r"‘Search Freewebnovel\.com\, on google’",
                    r"‘ Search Freewebnovel\.com\(\) ‘",
                    r"“Freewebnovel\.com \.”",
                    r"“Please reading on Freewebnovel\.com\.”",
                    r"“Search Freewebnovel\.com\. on google”",
                    r"“Read more on Freewebnovel\.com\. org”",
                    r"Thank you for reading on FreeWebNovel\.me",
                    r"Please reading \-on Freewebnovel\.com",
                    r"”Search \(Freewebnovel\.com\(\) on google\”\?",
                    r"“Please reading on Freewebnovel\.com \:”",
                    r"”Please reading on Freewebnovel\.com\.”\?",
                    r"“Please reading on Freewebnovel\.com\&gt\; ”",
                ],
                "i": [r"\[ Follow current novels on Freewebnovel\.com \]"],
            }
        )

    def select_search_item_list(self, query: str) -> Iterable[PageSoup]:
        soup = self.scraper.post_soup(
            f"{self.scraper.origin}search/",
            {"keyword": query},
        )
        return soup.select(".col-content .con .txt h3 a")

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        card = soup.closest(".con")
        cover = image_url(self, card.select_one(".pic img")) if card else ""
        return SearchResult(
            title=soup.text.strip(),
            url=self.absolute_url(soup.get("href")),
            cover=cover,
        )

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".m-desc .inner")
        if not tag:
            return
        lines: List[str] = []
        for p in tag.select("p"):
            text = p.get_text(" ", strip=True)
            if not text:
                continue
            # A paragraph starting with a dash continues the sentence before it.
            if lines and text.startswith("–"):
                lines[-1] += " " + text
            else:
                lines.append(text)
        novel.synopsis = "\n".join(lines)

    @staticmethod
    def _info_value(soup: PageSoup, label: str) -> str:
        for item in soup.select(".m-imgtxt .txt .item"):
            icon = item.select_one(".glyphicon[title]")
            if icon and icon.get("title") == label:
                value = item.select_one(".right")
                return value.get_text(" ", strip=True)
        return ""

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        alt_titles = self._info_value(soup, "Alternative names")
        if alt_titles:
            novel.alternative_titles = [
                t.strip() for t in re.split(r"\s*[,;]\s*", alt_titles) if t.strip()
            ]
        status = self._info_value(soup, "Status")
        novel.status = parse_status(status.lower()) or NovelStatus.unknown.value

    @staticmethod
    def _parse_total_pages(value: Any) -> int:
        try:
            return max(1, int(value or 1))
        except (TypeError, ValueError):
            return 1

    def _more_chapter_tags(self, novel_url: str) -> List[PageSoup]:
        tags: List[PageSoup] = []
        seen = set()
        page, total_pages = 1, 1
        while page <= total_pages and page <= 100:
            try:
                data = self.scraper.get_json(
                    f"{novel_url}?ajax=chapters&page={page}&pageSize={_CHAPTERS_PER_REQUEST}",
                    headers={"X-Requested-With": "XMLHttpRequest"},
                )
            except Exception as e:
                # A partial chapter list must not be saved as the complete one.
                raise RuntimeError(f"Chapter list page {page} failed: {e}") from e
            total_pages = self._parse_total_pages(data.get("totalPage"))
            added = 0
            for a in self.scraper.make_soup(data.get("html") or "").select("li > a[href]"):
                href = a.get("href")
                if href in seen:
                    continue
                seen.add(href)
                tags.append(a)
                added += 1
            if added == 0:
                break
            page += 1
        return tags

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> Iterable[PageSoup]:
        listed = list(tag.select("#idData li > a[href]"))
        seen = set()
        for chapter_tag in listed + self._more_chapter_tags(novel.url):
            href = chapter_tag.get("href")
            if href in seen:
                continue
            seen.add(href)
            yield chapter_tag

    def parse_chapter_item(self, soup: PageSoup, chapter_id: int) -> Chapter:
        return Chapter(
            id=chapter_id,
            url=self.absolute_url(soup.get("href")),
            title=soup.text.strip(),
        )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        # style element on page that hides usually last paragraph which contains randomised self-promo text
        has_promo = soup.find("style", string=re.compile(r"p:nth-last-child\(\d+\)"))
        body_tag = soup.select_one(".m-read .txt") or soup.select_one(self.chapter_body_selector)
        if not body_tag:
            chapter.body = ""
            return
        normalized_body = self.normalize_text(body_tag.outer_html)
        normalized_soup = PageSoup.create(normalized_body, parser="html.parser")
        if has_promo:
            match = re.search(r"p:nth-last-child\((\d+)\)", has_promo.text)
            if match:
                idx = int(match.group(1))
                paragraphs = normalized_soup.find_all("p")
                if 0 < idx <= len(paragraphs):
                    paragraphs[-idx].decompose()
        contents = normalized_soup.select_one(".txt") or normalized_soup
        chapter.body = self.cleaner.extract_contents(contents)
