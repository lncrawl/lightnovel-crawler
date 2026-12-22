"""truyenyy.mobi - Vietnamese web novel reader (WordPress).

The novel page carries metadata and the paged chapter list (``?trang=N``);
chapter text lives in ``#chapter-c``. Search uses the WordPress REST API.
"""

from html import unescape
import logging
import math
import re
from typing import Any, Iterable, List, Optional

from bs4 import Comment
from bs4.element import NavigableString

from lncrawl.core import Chapter, Novel, NovelStatus, SearchResult, SoupTemplate

logger = logging.getLogger(__name__)

API = "https://truyenyy.mobi/wp-json/wp/v2/novel"
CHAPTERS_PER_PAGE = 100
MAX_CHAPTER_PAGES = 200
# The site's own converter credit: a label at the start of a line in the block above "Văn án"
# ("Convert: <name>", "Converter: <name>", "CV: <name>").
_CONVERT_CREDIT_RE = re.compile(r"^\s*(?:convert(?:er)?|cv)\s*:", re.IGNORECASE | re.MULTILINE)
SITE_BOILERPLATE = "Chúng tôi rất vui khi các bạn đến với Website"


class TruyenYyCrawler(SoupTemplate):
    base_url = "https://truyenyy.mobi/"
    language = "vi"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    def search(self, query: str) -> Iterable[SearchResult]:
        data = self.scraper.get_json(API, params={"search": query, "per_page": 20})
        results: List[SearchResult] = []
        for item in data or []:
            title = self._clean_title((item.get("title") or {}).get("rendered", ""))
            link = item.get("link", "")
            if not title or not link:
                continue
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(link, page_url=self.scraper.origin),
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        soup = self.scraper.get_soup(novel.url)

        title = soup.select_one("h1.story-title a") or soup.select_one("h1.story-title")
        if title:
            novel.title = title.get_text(strip=True)

        authors = [
            a.get_text(strip=True)
            for a in soup.select('.info a[href*="tac-gia"]')
            if a.get_text(strip=True)
        ]
        novel.author = ", ".join(dict.fromkeys(authors))

        # Novel's own genres only: ".tag-list" is the site-wide genre menu.
        genres = [a.get_text(strip=True) for a in soup.select('a[itemprop="genre"]')]
        novel.tags = list(dict.fromkeys(t for t in genres if t))

        status_tag = soup.select_one(".info .text-success")
        novel.status = self._parse_status(status_tag.get_text(strip=True) if status_tag else "")

        cover = soup.select_one(".book img[src]")
        if cover:
            src = cover.get("src")
            if src:
                novel.cover_url = self.absolute_url(src)

        desc = soup.select_one(".desc-text")
        credit_text = ""
        if desc:
            # The credit block (Tác giả, Editer, Convert…) sits above "Văn án"; only it can
            # carry the site's converter credit.
            credit_text = desc.get_text("\n", strip=True).split("Văn án", 1)[0]
            paragraphs = [p.get_text(" ", strip=True) for p in desc.select("p")]
            blurb: List[str] = []
            for text in paragraphs or [desc.get_text(" ", strip=True)]:
                # First paragraph is site boilerplate shared by every novel.
                if not text or text.startswith(SITE_BOILERPLATE):
                    continue
                if "Văn án" in text:
                    text = text.split("Văn án", 1)[1].strip()
                blurb.append(text)
            novel.synopsis = "\n".join(t for t in blurb if t)

        # Convert (machine translation) credit: flag only the affected novels.
        if _CONVERT_CREDIT_RE.search(credit_text):
            novel.is_mtl = True
            logger.warning("Novel marked as machine-translated (convert) by the site")

        total_tag = soup.select_one("#totalChapter")
        total = int(re.sub(r"\D", "", total_tag.get_text()) or 0) if total_tag else 0
        last_page = min(
            MAX_CHAPTER_PAGES,
            max(1, math.ceil(total / CHAPTERS_PER_PAGE)) if total else MAX_CHAPTER_PAGES,
        )

        novel.add_volume(title="Volume 1")
        seen = set()
        for page in range(1, last_page + 1):
            page_soup = (
                soup if page == 1 else self.scraper.get_soup(novel.url, params={"trang": page})
            )
            new = 0
            for a in page_soup.select("ul.list-chapter li a[href]"):
                href = self.absolute_url(a["href"], page_url=novel.url)
                if href in seen:
                    continue
                seen.add(href)
                new += 1
                title_text = str(a.get("title") or a.get_text(" ", strip=True) or "")
                novel.add_chapter(
                    volume=1,
                    title=title_text.strip(),
                    url=href,
                )
            # Overshooting ?trang=N repeats the last page: stop when nothing new.
            if new == 0:
                break
            if total and len(novel.chapters) >= total:
                break

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("#chapter-c")
        if not body:
            chapter.body = ""
            return
        paragraphs = body.find_all("p", recursive=False)
        # Server repeats passages back to back inside one text node; keep one copy.
        for p in paragraphs:
            root = p.tag
            if root is None:
                continue
            for node in list(root.find_all(string=True)):
                single = self._undouble(node)
                if single is not None:
                    node.replace_with(NavigableString(single))
        # Server duplicates every paragraph; keep one copy.
        texts = [p.get_text(" ", strip=True) for p in paragraphs]
        n = len(paragraphs)
        if n >= 2 and n % 2 == 0 and texts[: n // 2] == texts[n // 2 :]:
            paragraphs = paragraphs[: n // 2]
        elif n >= 2 and n % 2 == 0 and all(texts[i] == texts[i + 1] for i in range(0, n, 2)):
            paragraphs = paragraphs[::2]
        chapter.body = "".join(str(p) for p in paragraphs if p.get_text(strip=True))

    @staticmethod
    def _undouble(node: Any) -> Optional[str]:
        """Return one copy when a text node is the same passage written twice, else None."""
        if isinstance(node, Comment):
            return None
        s = str(node).strip()
        for cut in range(len(s) // 2 - 3, len(s) // 2 + 4):
            if cut <= 0 or cut >= len(s) or not s[cut].isspace():
                continue
            first, second = s[:cut].strip(), s[cut:].strip()
            if len(first) >= 40 and first == second:
                return first
        return None

    @staticmethod
    def _parse_status(label: str) -> str:
        low = (label or "").lower()
        if "hoàn thành" in low or "full" in low:
            return NovelStatus.completed.value
        if "tạm" in low:
            return NovelStatus.hiatus.value
        if "đang" in low or "còn tiếp" in low:
            return NovelStatus.ongoing.value
        return NovelStatus.unknown.value

    @staticmethod
    def _clean_title(raw: Any) -> str:
        return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", raw or ""))).strip()
