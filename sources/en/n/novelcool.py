import logging
import re
from typing import Iterable, List

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import drop_matching, image_url

logger = logging.getLogger(__name__)

_STATUSES = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "finished": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.hiatus.value,
    "cancelled": NovelStatus.hiatus.value,
}

# Site notices and watermarks mixed into chapter bodies, not part of the text.
_SITE_NOTE_RE = re.compile(
    r"^published\s+at\s+\d"
    r"|^if audio player doesn't work"
    r"|upload first at"
    r"|visit novelnext"
    r"|updated first on this website"
    r"|visit readel\.me"
    r"|^\(end of this chapter\)"
    r"|if you find any errors \("
    r"|please report us if you find any errors",
    re.IGNORECASE,
)


def _strip_site_notes(body: str) -> str:
    return drop_matching(body, _SITE_NOTE_RE, max_length=200)


class NovelCool(SoupTemplate):
    has_manga = True
    base_url = "https://www.novelcool.com/"
    can_search = True

    novel_title_selector = "h1.bookinfo-title"
    novel_cover_selector = "div.bookinfo-pic img"
    novel_genres_selector = (
        ".bookinfo-category-list span[itemprop='keywords'] a[href^='/category/']"
    )
    novel_alt_titles_selector = "span[itemprop='alternateName']"
    chapter_list_selector = ".chapter-item-list a"
    chapter_title_selector = ".chapter-item-title"
    chapter_list_reverse = True

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            {
                ".chapter-title",
                ".chapter-start-mark",
                ".chapter-end-mark",
                'div[model_target_name="report"]',
            }
        )

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self._home()}search/?name={query}")
        results: List[SearchResult] = []
        for item in soup.select("div.book-item"):
            a = item.select_one(".book-info a[itemprop='url']")
            if not a:
                continue
            results.append(
                SearchResult(
                    title=str(a.get("title") or a.text).strip(),
                    url=self.absolute_url(str(a.get("href") or "")),
                    cover=image_url(self, item.select_one("img[itemprop='image']")),
                )
            )
        return results

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one("h1.bookinfo-title")
        if not tag:
            raise LNException("No novel title")
        novel.title = tag.text.strip()
        self._novel_title = novel.title
        logger.info("Novel title: %s", novel.title)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        creator = soup.select_one(".bookinfo-author span[itemprop='creator']")
        if creator:
            novel.author = re.sub(r"^Author:\s*", "", creator.get_text(" ", strip=True))
        logger.info("Novel author: %s", novel.author)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = []

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        synopsis_tag = soup.select_one(".bookinfo-summary") or soup.select_one(".bk-summary-txt")
        if synopsis_tag:
            synopsis = synopsis_tag.get_text("\n", strip=True)
            if synopsis.upper() != "N/A":
                novel.synopsis = synopsis
        logger.info("Novel synopsis: %s", novel.synopsis)

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status = ""
        for label in soup.select(".bookinfo-category-list span"):
            if label.get_text(strip=True).lower() == "status:":
                value = label.next_sibling
                status = value.get_text(strip=True) if value else ""
                break
        novel.status = _STATUSES.get(status.lower(), NovelStatus.unknown.value)

    def parse_chapter_title(self, soup: PageSoup, chapter: Chapter) -> None:
        title_tag = soup.select_one(self.chapter_title_selector) or soup
        title = title_tag.text.strip()
        novel_title = str(getattr(self, "_novel_title", ""))
        if novel_title:
            prefix = f"{novel_title} ".lower()
            if title.lower().startswith(prefix):
                title = title[len(prefix) :].strip()
        chapter.title = title

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        chapter_start = soup.select_one(".chapter-start-mark")
        if not chapter_start:
            chapter.body = self._manga_body(chapter, soup)
            return

        body_parts = chapter_start.parent
        if not body_parts:
            raise LNException(f"Missing chapter body at {chapter.url}")

        chapter_title = soup.select_one(".chapter-title")
        if chapter_title:
            chapter_title.extract()
        chapter_start.extract()

        for report in body_parts.find_all("div", {"model_target_name": "report"}):
            report.extract()
        for junk in body_parts.find_all("p", {"class": "chapter-end-mark"}):
            junk.extract()

        chapter.body = _strip_site_notes(self.cleaner.extract_contents(body_parts))

    def _manga_body(self, chapter: Chapter, soup: PageSoup) -> str:
        page_urls = list(
            dict.fromkeys(
                str(o.get("value")) for o in soup.select("select.sl-page option") if o.get("value")
            )
        ) or [chapter.url]

        body = soup.new_tag("div")
        for page_url in page_urls:
            page = self.scraper.get_soup(page_url)
            for img in page.select("img.mangaread-manga-pic"):
                src = str(img.get("src") or img.get("data-src") or "")
                if src:
                    body.append(page.new_tag("img", src=src))
        return self.cleaner.extract_contents(body)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
