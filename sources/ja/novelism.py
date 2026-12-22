import json
import logging
import re
from typing import Iterable, List, Set

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate

logger = logging.getLogger(__name__)

CONTENT_RE = re.compile(r'content:"((?:[^"\\]|\\.)*)"')


class NovelismCrawler(SoupTemplate):
    base_url = "https://novelism.jp/"
    language = "ja"
    has_mtl = False
    can_search = True

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup("https://novelism.jp/search", params={"search": query})
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for anchor in soup.select("a[href]"):
            href = str(anchor.get("href") or "")
            if not re.match(r"^/novel/[A-Za-z0-9_-]{10,}/?$", href):
                continue
            title = anchor.get_text(" ", strip=True)
            if not title or href in seen:
                continue
            seen.add(href)
            results.append(SearchResult(title=title, url=self.absolute_url(href)))
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        soup = self.scraper.get_soup(self.absolute_url(novel.url))

        title = soup.select_one("h1")
        if title:
            novel.title = title.get_text(" ", strip=True)

        synopsis = soup.select_one('meta[name="description"]')
        if synopsis:
            novel.synopsis = str(synopsis.get("content") or "").strip()

        author = soup.select_one("a[href*='/user/'] span.sr-only")
        if not author:
            author = soup.select_one("a[href*='/user/']")
        if author:
            novel.author = author.get_text(strip=True)

        cover = soup.select_one('meta[property="og:image"], meta[name="og:image"]')
        if cover and cover.get("content"):
            novel.cover_url = str(cover.get("content") or "")

        genres = [a.get_text(strip=True) for a in soup.select("a[href*='/novel/genre/']")]
        tags = [a.get_text(strip=True) for a in soup.select("a[href*='/novel/keyword/tag/']")]
        novel.tags = list(dict.fromkeys(genres + tags))

        volume = novel.add_volume(title="Volume 1")
        seen: Set[str] = set()
        for anchor in soup.select("a[href*='/article/']"):
            url = self.absolute_url(anchor.get("href"))
            if url in seen:
                continue
            seen.add(url)
            novel.add_chapter(
                volume=volume.id,
                title=anchor.get_text(" ", strip=True),
                url=url,
            )

    def download_chapter(self, chapter: Chapter) -> None:
        response = self.scraper.get(self.absolute_url(chapter.url))
        matches = CONTENT_RE.findall(response.text)
        if not matches:
            chapter.body = ""
            return
        raw = max(matches, key=len)
        try:
            content = json.loads('"' + raw + '"')
            ops = json.loads(content)
        except Exception:
            logger.debug("Could not parse Novelism content", exc_info=True)
            chapter.body = ""
            return
        text = "".join(op.get("insert", "") for op in ops if isinstance(op.get("insert"), str))
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        chapter.body = "".join(
            f"<p>{line.strip()}</p>" for line in text.split("\n") if line.strip()
        )
