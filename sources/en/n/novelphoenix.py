# -*- coding: utf-8 -*-
import logging
import re
from typing import Iterable
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

# Watermark paragraphs injected mid-chapter. The wording is randomised and often
# omits the site name, so match the recurring themes instead of exact sentences.
_WATERMARK_RE = re.compile(
    r"novel\s*phoenix"
    r"|\bamazon\b.{0,120}\b(report|stolen|consent|unlawful\w*|theft|purloined|lifted|obtained|taken|violation)\b"
    r"|\b(report|stolen|consent|unlawful\w*|theft|purloined|lifted|obtained|taken|violation)\b.{0,120}\bamazon\b"
    r"|\b(stolen|theft|purloined|unlawful\w*|unauthori[sz]ed|pirate site)\b.{0,100}\b(author|report|violation|sightings?|content|story|tale|narrative|novel|book)\b"
    r"|without the author'?s (consent|approval|permission)"
    r"|\breport (the|any) (violation|sightings?|appearances?|instances?)\b"
    r"|\b(support|supports)\b.{0,60}\b(author|authors|creativity)\b.{0,80}\b(there|original|official|visiting|finding|seeking|reading)\b"
    r"|\bsupport (the )?(original )?(creators?|authors?)\b.{0,3}$"
    r"|\b(pirated|pirate)\b.{0,60}\b(copy|site|version)\b"
    r"|\b(official|preferred) (release|platform)\b.{0,60}\b(support|author|novel)\b"
    r"|\b(original|official|genuine|true) (site|source|version|home|story|platform)\b.{0,80}\b(novel|story|tale|narrative|book|author|support)\b"
    r"|\b(novel|story|tale|narrative|book)\b.{0,60}\b(hosted|published|found|available|is from|true home|originates)\b.{0,40}\b(another|different|elsewhere|original|official|other)\b",
    re.IGNORECASE,
)


class NovelPhoenixCrawler(SoupTemplate):
    base_url = ["https://novelphoenix.com/"]
    language = "en"
    can_search = True

    novel_title_selector = "h1"

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            {
                ".free-support-top",
                ".free-support-bottom",
                ".chapter-nav",
            }
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}search?keyword={quote_plus(query)}")
        results: list[SearchResult] = []
        seen = set()
        for a in soup.select("li.novel-item a[href*='/novel/']"):
            href = str(a.get("href") or "")
            if "/chapter" in href:
                continue
            url = self.absolute_url(href)
            title = str(a.get("title") or a.get_text(" ", strip=True))
            if not title or url in seen:
                continue
            seen.add(url)
            cover = image_url(self, a.select_one(".novel-cover img"))
            results.append(SearchResult(title=title, url=url, info="", cover=cover))
        return results[:20]

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one(".novel-title") or soup.select_one("h1")
        if title:
            novel.title = title.text.strip()

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one(".cover img") or soup.select_one(".novel-cover img")
        if cover:
            novel.cover_url = self.absolute_url(
                str(cover.get("src") or cover.get("data-src") or "")
            )

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author = soup.select_one(".author")
        if author:
            novel.author = re.sub(r"^\s*Author\s*:\s*", "", author.text.strip())

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        synopsis = soup.select_one(".summary .content") or soup.select_one(".summary")
        if not synopsis:
            return
        for heading in synopsis.select("h1, h2, h3, h4, h5, h6"):
            heading.decompose()
        novel.synopsis = self.cleaner.extract_contents(synopsis)

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        novel.genres = [
            a.text.strip()
            for a in soup.select(".categories a.property-item[href*='/genre-']")
            if a.text.strip()
        ]

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        slug = self.absolute_url(novel.url).rstrip("/")
        if slug.endswith("/chapters"):
            slug = slug[: -len("/chapters")]
        first = self.scraper.get_soup(slug + "/chapters")

        last_page = 1
        for a in first.select('a[href*="chapters?page="]'):
            match = re.search(r"page=(\d+)", str(a.get("href") or ""))
            if match:
                last_page = max(last_page, int(match.group(1)))

        found: dict[int, tuple[str, str]] = {}
        for page in range(1, last_page + 1):
            page_soup = (
                first if page == 1 else self.scraper.get_soup(f"{slug}/chapters?page={page}")
            )
            for a in page_soup.select("#chapter-list-page a[href*='/chapter-']"):
                match = re.search(r"/chapter-(\d+)", str(a.get("href") or ""))
                if not match:
                    continue
                number = int(match.group(1))
                label = a.select_one(".chapter-title")
                title = ((label or a).get_text(" ", strip=True)) or f"Chapter {number}"
                found[number] = (title, self.absolute_url(str(a.get("href") or "")))

        for number in sorted(found):
            title, url = found[number]
            novel.add_chapter(title=title, url=url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        contents = soup.select_one("#content")
        if not contents:
            chapter.body = ""
            return
        for node in contents.find_all(["p", "div"]):
            text = node.get_text(" ", strip=True)
            if len(text) < 160 and _WATERMARK_RE.search(text):
                node.decompose()
        chapter.body = self.cleaner.extract_contents(contents)
