"""novelup.plus — NovelUp Plus, Hobby Japan's original Japanese web novel site."""

import logging
import re
from typing import Any, Iterable, List, Optional, Set

from lncrawl.core import Chapter, CrawlerTemplate, Novel, PageSoup, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_STATUSES = {
    "連載中": "Ongoing",
    "連載": "Ongoing",
    "完結": "Completed",
    "完結済み": "Completed",
    "休載": "Hiatus",
    "休載中": "Hiatus",
    "中断": "Hiatus",
}


class NovelUpCrawler(CrawlerTemplate):
    base_url = "https://novelup.plus/"
    language = "ja"
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _story_id(self, url: str = "") -> str:
        match = re.search(r"/story/(\d+)", url or self.absolute_url(self.novel_url))
        return match.group(1) if match else ""

    def _card(self, card: PageSoup) -> Optional[SearchResult]:
        title = card.select_one(".story_name a")
        if not title:
            return None
        info: List[Any] = []
        author = card.select_one(".story_author_name a")
        if author:
            info.append(author.get_text(" ", strip=True))
        genre = card.select_one(".story_genre")
        if genre:
            info.append(genre.get_text(" ", strip=True))
        episodes = card.select_one(".story_episode_count")
        if episodes:
            info.append(episodes.get_text(" ", strip=True))
        return SearchResult(
            title=title.get_text(" ", strip=True),
            url=self.absolute_url(title.get("href"), page_url=self._home()),
            info=" | ".join(x for x in info if x),
        )

    def _collect_cards(self, soup: PageSoup, seen: Set[str]) -> List[SearchResult]:
        cards: List[SearchResult] = []
        for card in soup.select(".story_card"):
            item = self._card(card)
            if item is None or item.url in seen:
                continue
            seen.add(item.url)
            cards.append(item)
        return cards

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        soup = self.scraper.get_soup(
            f"{self._home()}search",
            params={"q": query, "search[story]": "1"},
        )
        return self._collect_cards(soup, set())

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        novel.edition = "Web Novel"
        story_id = self._story_id(self.absolute_url(novel.url))
        if not story_id:
            raise LNException(f"Cannot determine story id from {novel.url!r}")
        story_url = f"{self._home()}story/{story_id}"
        soup = self.scraper.get_soup(story_url)

        heading = soup.select_one("h1")
        if not heading:
            raise LNException(f"Cannot parse NovelUp story at {novel.url!r}")
        novel.title = heading.get_text(" ", strip=True)

        cover = soup.select_one('meta[property="og:image"]')
        if cover and cover.get("content"):
            novel.cover_url = str(cover.get("content") or "")

        author = soup.select_one(".storyAuthor") or soup.select_one(
            'a[href*="/user/"][href$="/profile"]'
        )
        if author:
            novel.author = author.get_text(" ", strip=True)

        synopsis = soup.select_one(".novel_synopsis")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)

        genres: List[Any] = []
        status = "Ongoing"
        lamp = soup.select_one(".state_lamp")
        if lamp:
            for span in lamp.select("span"):
                text = span.get_text(" ", strip=True)
                if not text:
                    continue
                if text in _STATUSES:
                    status = _STATUSES[text]
                elif "編" in text or text in ("短編", "長編"):
                    continue
                else:
                    genres.append(text)
        novel.status = status

        tags: List[Any] = []
        table = PageSoup()
        for th in soup.select("th"):
            if th.get_text(strip=True) in ("タグ", "セルフレイティング"):
                table = next(th.parents("table"), PageSoup())
                break
        if table:
            for row in table.select("tr"):
                header = row.find("th")
                cell = row.find("td")
                if not header or not cell:
                    continue
                label = header.get_text(strip=True)
                if label == "タグ":
                    tags.extend(
                        a.get_text(" ", strip=True)
                        for a in cell.select("a")
                        if a.get_text(strip=True)
                    )
                elif label == "セルフレイティング":
                    tags.extend(
                        p.get_text(" ", strip=True)
                        for p in cell.select("p")
                        if p.get_text(strip=True)
                    )
                elif label == "総エピソード数":
                    text = cell.get_text(" ", strip=True)
                    if text:
                        tags.append(f"総エピソード数：{text}")
                elif label == "文字数":
                    text = cell.get_text(" ", strip=True)
                    if text:
                        tags.append(f"文字数：{text}")

        novel.alternative_titles = []
        novel.genres = list(dict.fromkeys(genres))
        novel.tags = list(dict.fromkeys(tags))

        last_page = 1
        for anchor in soup.select('a[href*="?p="]'):
            match = re.search(r"[?&]p=(\d+)", str(anchor.get("href") or ""))
            if match:
                last_page = max(last_page, int(match.group(1)))
        last_page = min(last_page, 200)

        volume = novel.add_volume(title="Volume 1")
        seen_urls: Set[str] = set()
        for page in range(1, last_page + 1):
            page_soup = soup if page == 1 else self.scraper.get_soup(f"{story_url}?p={page}")
            for anchor in page_soup.select("a.episodeTitle[href]"):
                href = anchor.get("href")
                if not href or f"/story/{story_id}/" not in href:
                    continue
                url = self.absolute_url(href, page_url=story_url)
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                novel.add_chapter(
                    title=anchor.get_text(" ", strip=True),
                    url=url,
                    volume=volume.id,
                )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = soup.select_one("#episode_content") or soup.select_one(".content")
        chapter.body = self.cleaner.extract_contents(body) if body else ""
