"""solispia.com / pink.solispia.com — Solispia, a Japanese free web novel site."""

import logging
from typing import Iterable, List, Optional, Set
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_STATUSES = {
    "完結": "Completed",
    "完結済み": "Completed",
    "休載": "Hiatus",
    "休載中": "Hiatus",
}


class SolispiaCrawler(SoupTemplate):
    base_url = [
        "https://solispia.com/",
        "https://pink.solispia.com/",
    ]
    language = "ja"
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _pass_r18_gate(self, soup: PageSoup, novel_url: str) -> Optional[PageSoup]:
        form = soup.select_one('form[action*="/r18/proceed"]')
        if not form:
            return None
        token_el = form.select_one('input[name="_token"]')
        token = token_el.get("value") if token_el else ""
        if not token:
            return None
        intended_el = form.select_one('input[name="intended"]')
        intended = intended_el.get("value") if intended_el else ""
        action = self.absolute_url(form.get("action"), page_url=novel_url)
        self.scraper.submit_form(action, data={"_token": token, "intended": intended or novel_url})
        logger.info("Passed Solispia R18 age gate")
        return self.scraper.get_soup(novel_url)

    def _parse_card(self, card: PageSoup, page_url: str) -> Optional[SearchResult]:
        link = card.select_one("a.green-underline") or card.select_one('a[href*="/title/"]')
        if not link:
            return None
        info: List[str] = []
        author = card.select_one("a.orange-underline")
        if author:
            info.append(author.get_text(" ", strip=True))
        for span in card.select(".genre, .classification"):
            text = span.get_text(" ", strip=True)
            if text:
                info.append(text)
        cover = card.select_one("img.novel-cover-image")
        if cover and cover.get("alt") == "No cover image":
            cover = PageSoup()
        return SearchResult(
            title=link.get_text(" ", strip=True),
            url=self.absolute_url(link.get("href"), page_url=page_url),
            info=" | ".join(dict.fromkeys(info)),
            cover=image_url(self, cover, page_url=page_url),
        )

    def _collect(self, soup: PageSoup, page_url: str) -> List[SearchResult]:
        items: List[SearchResult] = []
        for card in soup.select(".novel-content"):
            item = self._parse_card(card, page_url)
            if item is not None:
                items.append(item)
        return items

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        home = self._home()
        soup = self.scraper.get_soup(
            f"{home}search",
            params={"searchType": "novel", "query": query},
        )
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for item in self._collect(soup, home):
            if item.url in seen:
                continue
            seen.add(item.url)
            results.append(item)
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        novel.edition = "Web Novel"
        novel_url = self.absolute_url(novel.url)
        novel.is_adult = (urlparse(novel_url).hostname or "").startswith("pink.")
        soup = self.scraper.get_soup(novel_url)
        gated = self._pass_r18_gate(soup, novel_url)
        if gated is not None:
            soup = gated

        heading = soup.select_one("h1")
        if not heading:
            raise LNException(f"Cannot parse Solispia title at {novel.url!r}")
        novel.title = heading.get_text(" ", strip=True)

        cover = soup.select_one("img.main-cover-image")
        if cover and cover.get("src"):
            novel.cover_url = self.absolute_url(cover.get("src"), page_url=novel_url)
        else:
            meta = soup.select_one('meta[property="og:image"]')
            if meta and meta.get("content"):
                novel.cover_url = self.absolute_url(meta.get("content"))

        author = soup.select_one('.author a[href*="/user/"]') or soup.select_one(
            "a.main-user-underline"
        )
        if author:
            novel.author = author.get_text(" ", strip=True)

        synopsis = soup.select_one(".summary")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)

        genres: List[str] = []
        tags: List[str] = []
        status = "Ongoing"
        for span in soup.select(".tag-large span"):
            text = span.get_text(" ", strip=True)
            if not text:
                continue
            classes = str(span.get("class") or "").split()
            if "genre" in classes:
                genres.append(text)
            elif "tag-status" in classes:
                status = _STATUSES.get(text, status)
            else:
                tags.append(text)
        novel.genres = list(dict.fromkeys(genres))
        novel.tags = list(dict.fromkeys(tags))
        novel.status = status

        root = soup.select_one(".chapters")
        groups = root.select("details.chapter-group") if root else []
        seen_urls: Set[str] = set()

        def add_chapter(anchor: PageSoup, volume_id: int) -> None:
            href = anchor.get("href")
            if not href:
                return
            url = self.absolute_url(href, page_url=novel_url)
            if url in seen_urls:
                return
            seen_urls.add(url)
            title = str(anchor.get("data-subtitle") or anchor.get_text(" ", strip=True)).strip()
            novel.add_chapter(title=title, url=url, volume=volume_id)

        if groups:
            for index, group in enumerate(groups, 1):
                title_tag = group.select_one(".chapter-title")
                title = title_tag.get_text(" ", strip=True) if title_tag else ""
                volume = novel.add_volume(id=index, title=title or f"Volume {index}")
                for anchor in group.select("a.row-link[data-novel-id]"):
                    add_chapter(anchor, volume.id)
        else:
            volume = novel.add_volume(id=1, title="Volume 1")
            if root:
                for anchor in root.select("a.row-link[data-novel-id]"):
                    add_chapter(anchor, volume.id)

        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = soup.select_one("#novelContent") or soup.select_one("#novelContentVertical")
        chapter.body = self.cleaner.extract_contents(body) if body else ""
