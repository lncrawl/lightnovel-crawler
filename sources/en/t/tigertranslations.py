# -*- coding: utf-8 -*-
from html import escape
import logging
from typing import Iterable, List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)


class TigerTranslations(SoupTemplate):
    base_url = "https://tigertranslations.org/"
    can_search = True

    removable_texts = ["Page 1", "Page 2", "Next Chapter", "Previous Chapter"]

    novel_title_selector = "h1.entry-title"
    novel_cover_selector = "div.entry-content img"

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        novel.author = "TigerTranslations"

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        content = soup.select_one("div.entry-content")
        if not content:
            return
        for line in content.get_text("\n", strip=True).splitlines():
            if "author:" in line.lower():
                novel.author = line[line.find(":") + 1 :].strip()
                novel.translators = ["TigerTranslations"]
                break
        novel.synopsis = self._synopsis(content)
        first = content.find("p")
        if first and first.tag is not None:
            titles: List[str] = []
            for bit in first.tag.strings:
                text = str(bit).strip()
                if text and text != novel.title and text not in titles:
                    titles.append(text)
            novel.alternative_titles = titles

    @staticmethod
    def _synopsis(content: PageSoup) -> str:
        paragraphs: List[str] = []
        after_author = False
        for p in content.find_all("p", recursive=False):
            text = p.get_text(" ", strip=True)
            if not after_author:
                after_author = text.lower().startswith("author:")
                continue
            if text.lower().startswith("chapter"):
                break
            if text:
                paragraphs.append(f"<p>{escape(text)}</p>")
        return "".join(paragraphs)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        content = soup.select_one("div.entry-content")
        if not content:
            return
        links = [a for a in content.select("a") if a.text.strip().lower().startswith("chapter")]
        for i, a in enumerate(links):
            url = self.absolute_url(str(a.get("href") or ""))
            if any(self.absolute_url(str(b.get("href") or "")) == url for b in links[i + 1 :]):
                continue
            novel.chapters.append(Chapter(id=len(novel.chapters) + 1, url=url, title=a.text))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        contents_html = soup.select_one("div.entry-content")
        body = self.cleaner.extract_contents(contents_html)
        for text in self.removable_texts:
            body = body.replace(text, "")
            body = body.replace(text.upper(), "")
            body = body.replace(text.lower(), "")
        chapter.body = body

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.base_url[0]}?s={quote_plus(query)}")
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select(".entry-title a"):
            url = self.absolute_url(str(a.get("href") or ""))
            if not url or url in seen:
                continue
            seen.add(url)
            page = self.scraper.get_soup(url)
            content = page.select_one("div.entry-content")
            if not content:
                continue
            if not any(x.text.strip().lower().startswith("chapter") for x in content.select("a")):
                continue
            results.append(
                SearchResult(
                    title=a.text,
                    url=url,
                    info="",
                    cover=image_url(self, content.select_one("img")),
                )
            )
        return results
