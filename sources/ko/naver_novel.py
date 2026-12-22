"""Naver novels (novel.naver.com) - Korean: Challenge League only.

Only the Challenge League section (챌린지리그, ``/challenge/...``) is offered:
all its chapters are readable without login. The Webnovel section
(웹소설, ``/webnovel/...``) is paywalled and is not supported.
"""

import html
import logging
import re
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote_plus, urlparse

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    SoupTemplate,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

SITE = "https://novel.naver.com"
# Sections offered by this source.
SECTIONS = {
    "/challenge": "챌린지리그",
}
# Recognised in URLs but refused: paywalled.
PAYWALLED_SECTION = "/webnovel"
GENRES = [101, 102, 103, 104, 106, 109, 110, 111]
MAX_PAGES = 500

_NOVEL_ID_RE = re.compile(r"novelId=(\d+)")
_VOLUME_RE = re.compile(r"volumeNo=(\d+)")
_EMAIL_RE = re.compile(r"^작가\s*email", re.IGNORECASE)
_SIGNATURE_RE = re.compile(r"^《[^《》]+》$")


def _subject(node: Optional[PageSoup]) -> str:
    """Chapter title text without the UP/NEW bullet labels."""
    if not node:
        return ""
    for span in node.select("span"):
        classes = str(span.get("class") or "").split()
        if any(c.startswith("bullet") for c in classes):
            span.decompose()
    return node.get_text(" ", strip=True)


class NaverNovelCrawler(SoupTemplate):
    base_url = "https://novel.naver.com/"
    language = "ko"
    has_mtl = False
    can_search = True

    # -- URL helpers --------------------------------------------------- #

    @staticmethod
    def _novel_id(url: str) -> Optional[str]:
        match = _NOVEL_ID_RE.search(url or "")
        return match.group(1) if match else None

    @staticmethod
    def _section(url: str) -> Optional[str]:
        """Return "/challenge" or "/webnovel" from the URL path, else None."""
        path = urlparse(url or "").path
        for prefix in (*SECTIONS, PAYWALLED_SECTION):
            if path.startswith(prefix + "/"):
                return prefix
        return None

    @classmethod
    def _cards(cls, soup: PageSoup) -> List[Tuple[str, str, str]]:
        """(section, novel_id, title) for every offered novel link on a listing page."""
        titles: Dict[Tuple[str, str], str] = {}
        for a in soup.select('a[href*="/list?novelId="]'):
            href = a.get("href", "")
            prefix = cls._section(str(href or ""))
            novel_id = cls._novel_id(str(href or ""))
            if prefix not in SECTIONS or not novel_id:
                continue
            key = (prefix, novel_id)
            title = ""
            li = a.closest("li")
            if li:
                node = li.select_one("strong.title, span.title")
                if node:
                    title = node.get_text(" ", strip=True)
            if not title:
                img = a.select_one("img[alt]")
                title = (str(img.get("alt") or "")).strip() if img else ""
            if title and not titles.get(key):
                titles[key] = title
            else:
                titles.setdefault(key, "")
        return [(p, n, t) for (p, n), t in titles.items() if t]

    # -- crawler API --------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for prefix, label in SECTIONS.items():
            section = prefix.lstrip("/")
            soup = self.scraper.get_soup(
                f"{SITE}/search?keyword={quote_plus(query)}&section={section}&target=all&page=1"
            )
            for item in soup.select("ul.default_list li.item"):
                link = item.select_one('a[href*="/list?novelId="]')
                if not link:
                    continue
                href = link.get("href", "")
                novel_id = self._novel_id(str(href or ""))
                if not novel_id or self._section(str(href or "")) != prefix:
                    continue
                url = f"{SITE}{prefix}/list?novelId={novel_id}"
                if url in seen:
                    continue
                seen.add(url)
                title = item.select_one("span.title")
                author = item.select_one("span.author")
                author_text = author.get_text(" ", strip=True) if author else ""
                cover = image_url(self, item.select_one("img"))
                if cover and ("novel-phinf" not in cover or "_320_" in cover):
                    cover = ""
                results.append(
                    SearchResult(
                        title=(title or link).get_text(" ", strip=True),
                        url=url,
                        info=f"{label} · {author_text}" if author_text else label,
                        cover=cover,
                    )
                )
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        prefix = self._section(novel.url)
        if prefix == PAYWALLED_SECTION:
            raise LNException(
                "Naver Webnovel (novel.naver.com/webnovel) is not supported: most of its "
                "chapters are paid, so only a few are free. Use a Challenge League "
                "(novel.naver.com/challenge) novel instead."
            )
        novel_id = self._novel_id(novel.url)
        if not prefix or not novel_id:
            raise LNException(f"Unsupported Naver novel URL: {novel.url}")

        novel.edition = "Web Novel"

        soup = self.scraper.get_soup(f"{SITE}{prefix}/list?novelId={novel_id}")
        title = soup.select_one("h2.title")
        novel.title = title.get_text(" ", strip=True) if title else ""

        cover_tag = soup.select_one(".section_area_info .thumbnail img")
        cover = image_url(self, cover_tag)
        if cover:
            novel.cover_url = cover

        author = soup.select_one("div.info_group a.link")
        if author:
            novel.author = author.get_text(" ", strip=True)

        items = [s.get_text(" ", strip=True) for s in soup.select("div.info_group span.item")]
        if items:
            novel.tags = [items[0]]
        for text in items:
            if "완결" in text:
                novel.status = NovelStatus.completed.value
                break
            if "연재" in text:
                novel.status = NovelStatus.ongoing.value
                break

        summary = soup.select_one("span#summaryText")
        if summary:
            lines = [line.strip() for line in summary.get_text("\n").split("\n")]
            lines = [line for line in lines if line and not _EMAIL_RE.match(line)]
            if lines and _SIGNATURE_RE.match(lines[-1]):
                lines.pop()
            novel.synopsis = "\n".join(f"<p>{html.escape(line)}</p>" for line in lines)

        for number, title_text in self._episodes(prefix, novel_id):
            novel.add_chapter(
                title=title_text,
                url=f"{SITE}{prefix}/detail?novelId={novel_id}&volumeNo={number}",
            )

    def _episodes(self, prefix: str, novel_id: str) -> List[Tuple[int, str]]:
        found: Dict[int, str] = {}
        for page in range(1, MAX_PAGES + 1):
            url = f"{SITE}{prefix}/list?novelId={novel_id}"
            if page > 1:
                url += f"&page={page}"
            soup = self.scraper.get_soup(url)
            new_count = 0
            for li in soup.select("li.volumeComment"):
                link = li.select_one('a[href*="/detail?novelId="]')
                if not link:
                    continue
                match = _VOLUME_RE.search(str(link.get("href", "") or ""))
                if not match:
                    continue
                number = int(match.group(1))
                if number in found:
                    continue
                found[number] = _subject(li.select_one("p.subj"))
                new_count += 1
            if new_count == 0:
                break
        return sorted(found.items())

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("div.detail_view_content")
        if not body:
            logger.info("No readable text at %s (paid or unavailable); skipping", chapter.url)
            chapter.body = ""
            return
        for br in body.find_all("br"):
            br.replace_with("\n")
        lines: List[str] = []
        blocks = body.select("p") or [body]
        for block in blocks:
            for line in block.get_text().replace("\xa0", " ").split("\n"):
                line = line.strip()
                if line:
                    lines.append(f"<p>{html.escape(line)}</p>")
        if not lines:
            logger.info("Empty body at %s (paid or unavailable); skipping", chapter.url)
        chapter.body = "\n".join(lines)
