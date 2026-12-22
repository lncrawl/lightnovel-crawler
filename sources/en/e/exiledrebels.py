import logging
import re
from typing import Iterable, List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler

logger = logging.getLogger(__name__)

_CHAPTER_TEXT = re.compile(r"(?i)\b(chapter|prologue|epilogue|extra)\b\s*\d*")


class ExiledRebelsScanlations(Crawler):
    base_url = "https://exiledrebelsscanlations.com/"
    language = "en"
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self._home()}?s={quote_plus(query)}")
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select("a[href*='/novels/']"):
            url = self.absolute_url(str(a.get("href") or ""))
            if not re.search(r"/novels/[^/]+/?$", url) or url in seen:
                continue
            title = a.get_text(strip=True)
            if not title:
                continue
            seen.add(url)
            results.append(SearchResult(title=title, url=url, info="Exiled Rebels"))
        return results[:10]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        h1 = soup.select_one("h1")
        if h1:
            novel.title = h1.get_text(strip=True)
        else:
            title_tag = soup.select_one("title")
            title_text = title_tag.get_text() if title_tag else ""
            novel.title = title_text.split("–")[0]

        cover = soup.select_one('meta[property="og:image"]')
        if cover:
            novel.cover_url = str(cover.get("content") or "")
        desc = soup.select_one('meta[property="og:description"]') or soup.select_one(
            'meta[name="description"]'
        )
        if desc:
            novel.synopsis = str(desc.get("content") or "")

        contents = soup.select_one(".entry-content")
        if not contents:
            contents = PageSoup()
        seen = set()
        for p in contents.select("p"):
            text = p.get_text(" ", strip=True)
            if re.match(r"^by\s", text, re.IGNORECASE):
                if not novel.author:
                    novel.author = re.sub(r"^by\s+", "", text, flags=re.IGNORECASE).strip()
                continue
            if re.match(r"^Genre\s*:", text, re.IGNORECASE):
                novel.tags = [
                    tag.strip() for tag in text.split(":", 1)[1].split(",") if tag.strip()
                ]
                continue
            if re.match(r"^SUMMARY\s*:", text, re.IGNORECASE):
                summary: List[str] = []
                if p.tag is not None:
                    for sib in p.tag.find_next_siblings():
                        body = sib.get_text(" ", strip=True)
                        if not body:
                            break
                        summary.append(body)
                novel.synopsis = "\n".join(summary)
                break

        for a in contents.select("a[href]"):
            href = str(a.get("href") or "")
            text = a.get_text(strip=True)
            if href.rstrip("/") == novel.url.rstrip("/"):
                continue
            if "/novels/" in href or not _CHAPTER_TEXT.search(text):
                continue
            url = self.absolute_url(href)
            if url in seen:
                continue
            seen.add(url)
            novel.add_chapter(title=text, url=url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        contents = soup.select_one(".entry-content")
        if not contents:
            chapter.body = ""
            return
        self.cleaner.clean_contents(contents)
        chapter.body = str(contents)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
