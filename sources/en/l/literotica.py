import logging
import re
from typing import Iterable, List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler

logger = logging.getLogger(__name__)

PAGE_COUNT_RE = re.compile(r"Page \d+ of (\d+)")


class LiteroticaCrawler(Crawler):
    base_url = ["https://www.literotica.com/"]
    language = "en"
    is_adult = True
    request_rate_limit = 1
    can_search = True

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(
            f"https://search.literotica.com/?query={quote_plus(query)}", timeout=50
        )
        results: List[SearchResult] = []
        for item in soup.select("div.panel.ai_gJ > div.ai_iG > a.ai_ii"):
            title = item.get_text(" ", strip=True)
            if not title:
                continue
            results.append(
                SearchResult(title=title, url=self.absolute_url(str(item.get("href") or "")))
            )
            if len(results) >= 20:
                break
        return results

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url, timeout=50)
        series_link = soup.select_one('a[href*="/series/se/"]')
        is_series = "/series/" in novel.url or bool(series_link)

        if is_series:
            if "/series/" not in novel.url and series_link:
                soup = self.scraper.get_soup(
                    self.absolute_url(str(series_link.get("href") or "")), timeout=50
                )

            headline = soup.select_one('div[class*="_headline_"]')
            novel.title = headline.get_text(" ", strip=True) if headline else ""

            author = soup.select_one('a[href*="/authors/"]')
            if author:
                novel.author = str(author.get("title") or author.get_text(" ", strip=True)).strip()

            seen = set()
            for item in soup.select('a[href*="/s/"]'):
                title = item.get_text(" ", strip=True)
                url = self.absolute_url(str(item.get("href") or "").split("?")[0])
                if not title or url in seen:
                    continue
                seen.add(url)
                novel.add_chapter(title=title, url=url)
        else:
            headline = soup.select_one('div[class*="_headline_"]')
            novel.title = headline.get_text(" ", strip=True) if headline else ""

            author = soup.select_one('a[href*="/authors/"]')
            if author:
                novel.author = str(author.get("title") or author.get_text(" ", strip=True)).strip()

            synopsis = soup.select_one('div[class*="_widget__info_"]')
            if synopsis:
                novel.synopsis = self.cleaner.extract_contents(synopsis)

            novel.add_chapter(title=novel.title, url=novel.url)

        # The category in the breadcrumb ("First Time", "Taboo/Incest") is the
        # story's genre; it is not among the tag links.
        categories = [
            a.get_text(" ", strip=True)
            for li in soup.select('li[itemtype*="ListItem"]')
            for a in li.select('a[href^="/c/"]')
            if a.get_text(" ", strip=True)
        ]
        tags = [
            a.get_text(" ", strip=True)
            for a in soup.select('[class*="_tag_link_"]')
            if a.get_text(" ", strip=True)
        ]
        novel.tags = list(dict.fromkeys(categories + tags))

    def download_chapter(self, chapter: Chapter) -> None:
        url = chapter.url.split("?")[0]
        soup = self.scraper.get_soup(url, timeout=50)
        parts = [self._page_body(soup)]
        for page in range(2, self._page_count(soup) + 1):
            soup = self.scraper.get_soup(f"{url}?page={page}", timeout=50)
            parts.append(self._page_body(soup))
        chapter.body = "\n".join(part for part in parts if part)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)

    def _page_count(self, soup: PageSoup) -> int:
        match = PAGE_COUNT_RE.search(soup.get_text(" "))
        return int(match.group(1)) if match else 1

    def _page_body(self, soup: PageSoup) -> str:
        contents = soup.select_one('div[class*="_article__content_"]')
        if not contents:
            return ""
        for block in contents.select('[class*="_report_block_"]'):
            block.decompose()
        return self.cleaner.extract_contents(contents)
