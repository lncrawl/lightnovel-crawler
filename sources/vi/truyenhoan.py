"""truyenhoan.com - Vietnamese web novel reader.

Novel pages live at ``/<slug>.<id>/``; chapters are paginated on the novel page
with ``trang-N/``. Chapter text is in ``.chapter-c`` or ``#chapter-content``.
"""

import logging
import re
from typing import Iterable, List

from bs4 import Comment
from bs4.element import NavigableString

from lncrawl.core import Chapter, Novel, NovelStatus, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import image_url, require

logger = logging.getLogger(__name__)

# Site-name credit appended to the end of some chapter bodies,
# e.g. "...truyen full, truyenfull, truyenfullvn, truyenfulllive" or "truyenfull,truyenfull.com".
WATERMARK_RE = re.compile(r"\s*(?:truyen\s?full(?:vn|live|\.com)?[\s,.]*)+\s*$", re.IGNORECASE)


class TruyenHoanCrawler(SoupTemplate):
    base_url = "https://truyenhoan.com/"
    language = "vi"
    has_mtl = False
    can_search = True

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}tim-kiem", params={"q": query})
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = str(a.get("href", "") or "")
            if not re.match(r"^https://truyenhoan\.com/[a-z0-9-]+\.\d+/$", href):
                continue
            title = a.get_text(" ", strip=True)
            if not title or href in seen:
                continue
            seen.add(href)
            row = a.closest(".row")
            cover = row.select_one("[data-desk-image]") if row else None
            cover_url = (
                self.absolute_url(str(cover.get("data-desk-image")))
                if cover and cover.get("data-desk-image")
                else ""
            )
            results.append(
                SearchResult(
                    title=title,
                    url=href,
                    cover=cover_url,
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        match = re.search(r"^(https://truyenhoan\.com/[a-z0-9-]+\.\d+)/?", novel.url)
        match = require(match, "novel id", novel.url)
        base = match.group(1) + "/"

        soup = self.scraper.get_soup(base)

        title = soup.select_one("h1") or soup.select_one(".title")
        if title:
            novel.title = title.get_text(strip=True)

        author = soup.select_one(".info a")
        if author:
            novel.author = author.get_text(strip=True)

        novel.genres = [
            a.get_text(strip=True)
            for a in soup.select('.info a[itemprop="genre"]')
            if a.get_text(strip=True)
        ]
        novel.tags = [
            a.get_text(strip=True)
            for a in soup.select('.info a[href*="/tag/"]')
            if a.get_text(strip=True)
        ]
        logger.info("Novel tags: %s", novel.genres + novel.tags)

        status_label = soup.find("h3", string=re.compile(r"Trạng thái"))
        status_value = status_label.next_sibling if status_label else None
        if status_value:
            novel.status = self._parse_status(status_value.get_text(" ", strip=True))

        # ".desc" also holds the "latest chapters" box; the blurb is ".desc-text".
        synopsis = soup.select_one(".desc-text")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)

        for img in soup.select("img[src*='/medias/covers/']"):
            url = image_url(self, img)
            if url:
                novel.cover_url = url
                break

        pages = [int(x) for x in re.findall(r"/trang-(\d+)/", str(soup))]
        last_page = max(pages) if pages else 1

        novel.add_volume(title="Volume 1")
        seen = set()
        for page in range(1, last_page + 1):
            page_soup = soup if page == 1 else self.scraper.get_soup(f"{base}trang-{page}/")
            # Scope to the main list: the novel page also shows a "latest chapters" box first.
            for a in page_soup.select("ul.list-chapter a[href*='/chuong-']"):
                href = str(a.get("href", "") or "")
                if not re.match(
                    r"^https://truyenhoan\.com/[a-z0-9-]+/chuong-\d+\.html$",
                    str(href or ""),
                ):
                    continue
                if href in seen:
                    continue
                seen.add(href)
                novel.add_chapter(
                    volume=1,
                    title=a.get_text(" ", strip=True),
                    url=href,
                )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one(".chapter-c") or soup.select_one("#chapter-content")
        if not body:
            chapter.body = ""
            return
        root = body.tag
        if root is not None:
            for text in list(root.find_all(string=True)):
                if isinstance(text, Comment) or text.find_parent(["script", "style"]):
                    continue
                cleaned = WATERMARK_RE.sub("", text)
                if cleaned == text:
                    continue
                if cleaned.strip():
                    text.replace_with(NavigableString(cleaned))
                else:
                    text.extract()
        chapter.body = self.cleaner.extract_contents(body)

    @staticmethod
    def _parse_status(label: str) -> str:
        low = (label or "").lower()
        if "full" in low or "hoàn" in low:
            return NovelStatus.completed.value
        if "tạm" in low:
            return NovelStatus.hiatus.value
        if "đang" in low or "còn tiếp" in low:
            return NovelStatus.ongoing.value
        return NovelStatus.unknown.value
