import logging
import re
from typing import Iterable, List, Set

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate

logger = logging.getLogger(__name__)

_BANNER_MARK = "一秒记住"
_PLACEHOLDER_COVER = "zanwu"
_AD_MARK = "content_tip"
_AD_BLOCK = re.compile(r"<div[^>]*content_tip.*?</div>", re.DOTALL)
# long chapters are one page split in parts: "(第1/2页)" headings and a "本章未完" note
_PAGE_NOTE = re.compile(r"（本章未完[^）<]*）")
_PAGE_HEADING = re.compile(r"<p>[^<]*\(第\d+/\d+页\)</p>")


class Biquge365Crawler(SoupTemplate):
    base_url = "https://www.biquge365.net/"
    language = "zh"
    has_mtl = False
    can_search = True
    request_rate_limit = 1
    chapter_body_selector = "#txt"

    def _url(self, path: str) -> str:
        # absolute_url() strips the trailing slash, which these pages 404 without.
        return self.scraper.origin.rstrip("/") + path

    def _novel_results(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        # ul.search: search results; ul.gengxin: /sort/ and /full/ lists.
        for li in soup.select("ul.search li, ul.gengxin li"):
            a = li.select_one("span.name a[href^='/book/']")
            if not a:
                continue
            info_parts: List[str] = []
            for sel in ("span.lei", "span.jie", "span.zuo", "span.time"):
                part = li.select_one(sel)
                if part:
                    info_parts.append(part.get_text(" ", strip=True))
            results.append(
                SearchResult(
                    title=a.get_text(" ", strip=True),
                    # keep the trailing slash: /book/<id> without it is a 404
                    url=self._url(str(a["href"])),
                    info=" | ".join(p for p in info_parts if p),
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.post_soup(
            self._url("/s.php"),
            data={"type": "articlename", "s": query},
        )
        results = self._novel_results(soup)
        if not results:
            logger.debug("No search results for %r", query)
        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self.scraper.get_soup(novel.url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        detail = soup.select_one(".right_border") or soup
        h1 = detail.select_one("h1")
        novel.title = h1.text if h1 else ""
        logger.info("Novel title: %s", novel.title)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        detail = soup.select_one(".right_border") or soup
        author = detail.select_one(".xinxi a[href^='/author/']")
        if author:
            novel.author = author.text

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        detail = soup.select_one(".right_border") or soup
        img = detail.select_one(".zhutu img")
        if img and img.get("src"):
            src = str(img["src"])
            if _PLACEHOLDER_COVER not in src:
                novel.cover_url = self.absolute_url(src)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        detail = soup.select_one(".right_border") or soup
        for span in detail.select(".xinxi > span.x1"):
            text = span.text
            if text.startswith("类型："):
                category = text[len("类型：") :].strip()
                if category:
                    novel.tags = [category]

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        detail = soup.select_one(".right_border") or soup
        for span in detail.select(".xinxi > span.x1"):
            text = span.text
            if text.startswith("状态："):
                state = text[len("状态：") :]
                if "完结" in state:
                    novel.status = NovelStatus.completed.value
                elif "连载" in state:
                    novel.status = NovelStatus.ongoing.value

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        detail = soup.select_one(".right_border") or soup
        synopsis = detail.select_one(".xinxi .x3")
        if synopsis:
            text = synopsis.get_text("\n", strip=True)
            text = re.sub(r"^简介[:：]\s*", "", text)
            # the site appends a "--<novel title>" sign-off to every blurb
            if novel.title:
                text = re.sub(r"\s*--\s*" + re.escape(novel.title) + r"\s*$", "", text)
            novel.synopsis = text.strip()

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        book_id = re.search(r"/(?:book|newbook)/(\d+)", novel.url)
        if not book_id:
            logger.warning("No book id in %s", novel.url)
            return
        chapter_soup = self.scraper.get_soup(self._url(f"/newbook/{book_id.group(1)}/"))
        seen: Set[str] = set()
        novel.add_volume(id=1, title="正文")
        for a in chapter_soup.select("ul.info a[href^='/chapter/']"):
            url = self.absolute_url(str(a["href"]))
            if url in seen:
                continue
            seen.add(url)
            chapter_id = len(novel.chapters) + 1
            novel.add_chapter(
                id=chapter_id,
                url=url,
                title=a.text or f"Chapter {chapter_id}",
                volume=1,
            )
        if not novel.chapters:
            logger.warning("No chapters found on /newbook/ for %s", novel.url)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            chapter.body = ""
            return
        for p in soup.find_all("p"):
            if _BANNER_MARK in p.get_text():
                p.decompose()
        # Site ad blocks are sometimes injected as escaped text inside a paragraph.
        if soup.tag:
            for node in list(soup.tag.find_all(string=True)):
                if _AD_MARK in str(node):
                    node.replace_with(_AD_BLOCK.sub("", str(node)))
        html = self.cleaner.extract_contents(soup)
        html = _PAGE_NOTE.sub("", html)
        chapter.body = _PAGE_HEADING.sub("", html)
