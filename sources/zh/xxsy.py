import json
import logging
import re
from typing import Iterable, List, Set
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)


class XxsyCrawler(SoupTemplate):
    base_url = "https://www.xxsy.net/"
    language = "zh"
    has_mtl = False
    can_search = True
    chapter_body_selector = "#reader-content"

    def _site(self) -> str:
        return self.scraper.origin.rstrip("/")

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self._site()}/search/{quote(query)}")
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for a in soup.select("div.result-list a[href^='/book/']"):
            href = str(a["href"])
            li = a.closest("li")
            title_tag = li.select_one(".info h4 a") if li else None
            title = (title_tag or a).text
            if not title or href in seen:
                continue
            seen.add(href)
            cover = image_url(self, a.select_one("img"))
            result = SearchResult(
                title=title,
                url=self.absolute_url(href),
            )
            if cover:
                result["cover"] = cover
            results.append(result)
        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self.scraper.get_soup(novel.url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        id_match = re.search(r"/book/(\d+)", novel.url)
        if not id_match:
            raise LNException(f"Could not find book id in URL: {novel.url}")
        h1 = soup.select_one("h1")
        novel.title = h1.text if h1 else id_match.group(1)
        logger.info("Novel title: %s", novel.title)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        # Byline "文 / <author>" right after the title (the page JSON holds other
        # books' authors too).
        h1 = soup.select_one("h1")
        byline = h1.tag.find_next_sibling("span") if h1 and h1.tag else None
        match = re.match(r"文\s*/\s*(.+)", byline.get_text(strip=True)) if byline else None
        if match:
            novel.author = match.group(1).strip()
        logger.info("Novel author: %s", novel.author)

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status_text = " ".join(s.text for s in soup.select("p.sub-cols span"))
        if "完结" in status_text or "已完结" in status_text:
            novel.status = NovelStatus.completed.value
        elif "连载" in status_text:
            novel.status = NovelStatus.ongoing.value

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        raw = str(soup)
        match = re.search(r'"intro":"((?:[^"\\]|\\.)*)"', raw)
        if match:
            try:
                intro = json.loads('"' + match.group(1) + '"')
            except ValueError:
                intro = match.group(1)
            novel.synopsis = "".join(
                f"<p>{line.strip()}</p>" for line in intro.split("\n") if line.strip()
            )

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        img = soup.select_one("img[src*='bookcover.yuewen.com']")
        if img and img.get("src"):
            novel.cover_url = self.absolute_url(img["src"])

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        tags = [t.text for t in soup.select("p.sub-tags span, p.sub-tags a") if t.text]
        if tags:
            novel.tags = list(dict.fromkeys(tags))

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        id_match = re.search(r"/book/(\d+)", novel.url)
        if not id_match:
            raise LNException(f"Could not find book id in URL: {novel.url}")
        book_id = id_match.group(1)
        chapters_soup = self.scraper.get_soup(f"{self._site()}/chapterlist/{book_id}")
        # VIP chapters carry a lock <svg> icon and return only a short preview.
        # Link-less rows are volume headings ("雨信篇"); a volume is created
        # only when it has at least one free chapter.
        seen: Set[str] = set()
        vip_skipped = 0
        volume = None
        heading = ""
        for li in chapters_soup.select("div.profile-main li"):
            if li.find("svg"):
                vip_skipped += 1
                continue
            a = li.find("a", href=True)
            if not a:
                heading = li.text
                volume = None
                continue
            href = str(a.get("href") or "")
            if not re.search(r"/chapter/\d+/\d+$", href) or href in seen:
                continue
            seen.add(href)
            if volume is None:
                volume = novel.add_volume(
                    id=len(novel.volumes) + 1,
                    title=heading,
                )
            novel.add_chapter(
                url=self.absolute_url(href),
                title=a.text,
                volume=volume.id,
            )
        logger.info("Skipped %d VIP-locked chapter(s)", vip_skipped)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            logger.warning("No chapter content found at %s", chapter.url)
            chapter.body = ""
            return
        paragraphs = [p.text.strip() for p in soup.select("p") if p.text.strip()]
        chapter.body = "".join(f"<p>{text}</p>" for text in paragraphs)
