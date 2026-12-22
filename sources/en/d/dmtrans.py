import logging
from typing import Iterable, List
from urllib.parse import urlparse

from bs4 import Tag

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


class DMTranslations(Crawler):
    base_url = [
        "https://dmtranslationscn.com/",
    ]
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self._home()}novels/")
        query = query.lower()
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            title = a.get_text(" ", strip=True)
            path = urlparse(str(a.get("href") or "")).path
            if not title or path.count("/") != 2 or path == "/novels/":
                continue
            if query not in title.lower():
                continue
            url = self.absolute_url(str(a.get("href") or ""))
            key = urlparse(url).path.rstrip("/")
            if key in seen:
                continue
            seen.add(key)
            results.append(SearchResult(title=title, url=url))
        return results[:10]

    def read_novel(self, novel: Novel) -> None:
        logger.debug("Visiting %s", novel.url)
        soup = self.scraper.get_soup(novel.url)

        title_tag = soup.select_one(".entry-title")
        if not title_tag:
            raise LNException(f"Missing novel title at {novel.url}")
        novel.title = title_tag.text.strip()
        logger.info("Novel title: %s", novel.title)

        cover = soup.select_one("div.entry-content p img")
        if cover:
            novel.cover_url = self.absolute_url(str(cover.get("src") or ""))
        logger.info("Novel cover: %s", novel.cover_url)

        # The novel page names no author; the site only credits its own translation group.
        content = soup.find("div", {"class": "entry-content"})
        synopsis: List[str] = []
        if content:
            # The "Synopsis:" label is bold on some novels and plain text on others.
            marker = None
            if content.tag is not None:
                marker = content.tag.find(
                    string=lambda t: t is not None and t.strip().rstrip(":").strip() == "Synopsis"
                )
            node: PageSoup = PageSoup()
            if marker is not None:
                parent = marker.find_parent("p") or marker.parent
                if isinstance(parent, Tag):
                    node = PageSoup(parent)
            if node and node.tag is not None:
                for sib in node.tag.find_next_siblings():
                    sibling = PageSoup(sib) if isinstance(sib, Tag) else PageSoup()
                    if sibling.name != "p":
                        continue
                    if sibling.find("strong"):
                        break
                    text = sibling.get_text(" ", strip=True)
                    if text:
                        synopsis.append(text)
        novel.synopsis = "\n".join(synopsis)
        logger.info("Novel synopsis: %s", novel.synopsis)

        chapters = content.find_all("a") if content else []
        seen_urls = set()
        for a in chapters:
            href = str(a.get("href") or "")
            if not href:
                continue
            url = self.absolute_url(href)
            if url in seen_urls:
                continue
            seen_urls.add(url)
            chap_id = len(novel.chapters) + 1
            novel.add_chapter(url=url, title=a.get_text(strip=True) or f"Chapter {chap_id}")

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        body_parts = soup.select_one("div.entry-content")
        if not body_parts:
            chapter.body = ""
            return

        for content in body_parts.select("p"):
            text = content.text
            if any(bad in text for bad in ("Translator- DM", "Previous Chapter", "Next Chapter")):
                content.extract()

        chapter.body = self.cleaner.extract_contents(body_parts)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
