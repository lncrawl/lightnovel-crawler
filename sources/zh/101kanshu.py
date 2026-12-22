from html import escape
import logging
import re
from typing import Iterable, List, Set
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url, require

logger = logging.getLogger(__name__)

SITE = "https://101kks.com"


class Kanshu101Crawler(SoupTemplate):
    base_url = [
        "https://www.101kanshu.com",
        "https://101kanshu.com",
        "https://101kks.com",
    ]
    language = "zh"
    has_mtl = False
    can_search = True

    def _parse_list(self, soup: PageSoup, seen: Set[str]) -> List[SearchResult]:
        results: List[SearchResult] = []
        for li in soup.select("#article_list_content > li"):
            a = li.select_one("a.imgbox")
            href = str(a.get("href") or "") if a else ""
            if not a or not href:
                continue
            url = f"{SITE}{href}" if href.startswith("/") else href
            if url in seen:
                continue
            seen.add(url)
            title_a = li.select_one("h3 a")
            title = title_a.text if title_a else str(a.get("title") or "")
            info = [label.text for label in li.select(".labelbox label")]
            latest = li.select_one(".zxzj a")
            if latest:
                info.append("最近章節: " + latest.text)
            cover = a.select_one("img[data-src]")
            results.append(
                SearchResult(
                    title=title,
                    url=url,
                    info=" | ".join(info),
                    cover=image_url(self, cover),
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for page in range(1, 21):
            soup = self.scraper.get_soup(f"{SITE}/search/{quote(query)}/{page}.html")
            fresh = self._parse_list(soup, seen)
            if not fresh:
                break
            results.extend(fresh)
        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        match = re.search(r"/(?:book|txt)/(\d+)", novel.url)
        match = require(match, "novel id", novel.url)
        novel.url = f"{SITE}/book/{match.group(1)}.html"
        return self.scraper.get_soup(novel.url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        box = soup.select_one(".booknav2")
        if not box:
            raise LNException(f"Missing novel info block at {novel.url}")
        h1 = box.select_one("h1")
        novel.title = h1.text if h1 else ""
        logger.info("Novel title: %s", novel.title)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        box = soup.select_one(".booknav2")
        author = box.select_one("a[href*='/author/']") if box else None
        # 佚名 ("anonymous") is the site's placeholder when the author is unknown.
        if author and author.text != "佚名":
            novel.author = author.text

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one(".bookimg2 img")
        if cover and cover.get("src"):
            novel.cover_url = self.absolute_url(cover["src"])

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        box = soup.select_one(".booknav2")
        nav_text = " ".join(p.text for p in box.select("p")) if box else ""
        if "連載" in nav_text or "连载" in nav_text:
            novel.status = NovelStatus.ongoing.value
        elif any(k in nav_text for k in ("完本", "完結", "完结")):
            novel.status = NovelStatus.completed.value
        else:
            novel.status = NovelStatus.unknown.value

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        box = soup.select_one(".booknav2")
        category = box.select_one("a[href*='/novels/class/']") if box else None
        if category:
            novel.tags = [category.text]

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        syn = soup.select_one("div.navtxt")
        if not syn:
            return
        lines = [line.strip() for line in syn.get_text("\n").split("\n")]
        lines = [line for line in lines if line and not line.startswith(("小說關鍵詞", "【老書"))]
        novel.synopsis = "\n".join(lines)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        match = re.search(r"/book/(\d+)", novel.url)
        match = require(match, "novel id", novel.url)
        novel_id = match.group(1)
        chap_soup = self.scraper.get_soup(
            f"{SITE}/ajax_novels/chapterlist/{novel_id}.html",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        seen: Set[str] = set()
        items = []
        for a in chap_soup.select("li a[href*='/txt/']"):
            url = str(a.get("href") or "")
            if url.startswith("/"):
                url = f"{SITE}{url}"
            if not url or url in seen:
                continue
            seen.add(url)
            title = re.sub(r"^\d+\.\s*", "", a.text)
            items.append((title, url))
        if not items:
            raise LNException(f"Missing chapter list at {novel.url}")
        novel.add_volume(id=1)
        for title, url in items:
            novel.add_chapter(title=title, url=url, volume=1)
        logger.info("Found %d chapters", len(items))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        body = soup.select_one("#txtcontent")
        if not body:
            chapter.body = ""
            return
        body.decompose("div.txtad, script, ins, iframe, style")
        parts = []
        if body.tag:
            parts = [text.strip() for text in body.tag.stripped_strings if text.strip()]
        # The first text node repeats the chapter heading; the title is already set.
        title = (chapter.title or "").strip()
        if parts and parts[0] == title:
            parts = parts[1:]
        chapter.body = "".join(f"<p>{escape(text)}</p>" for text in parts)
