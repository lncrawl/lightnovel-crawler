import logging
import re
from typing import Iterable, List, Set
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

# Pasted "<book> <author> <N>字" or "《book》" first line.
PASTED_HEADER_RE = re.compile(r"《[^》]+》|.+?\s{2,}.+?\s{2,}\d[\d,]*字")
# Reward / comment buttons (whole line) and the site's mirror / ad lines (anywhere in the line).
REWARD_RE = re.compile(r"打赏\s*评论")
MIRROR_RE = re.compile(r"备用网址|无需翻墙|有爱爱每日更新|服务器在海外")
# 狗急跳墙 is also a common idiom: it marks the site's VPN line only in a short line with a URL or domain.
MIRROR_IDIOM_RE = re.compile(r"狗急跳墙")
URL_RE = re.compile(r"https?://|www\.|[\w-]+\.(?:com|net|org|cc)\b", re.IGNORECASE)


def _is_mirror(text: str) -> bool:
    if MIRROR_RE.search(text):
        return True
    return len(text) <= 60 and bool(MIRROR_IDIOM_RE.search(text) and URL_RE.search(text))


def _drop_junk_paragraphs(root: PageSoup) -> None:
    first = root.find("p")
    if first and PASTED_HEADER_RE.fullmatch(first.text):
        first.decompose()
    for p in root.select("p"):
        text = p.text
        if REWARD_RE.fullmatch(text) or _is_mirror(text):
            p.decompose()


class AliceSWCrawler(SoupTemplate):
    base_url = [
        "https://www.alicesw.com/",
        "https://alicesw.com/",
    ]
    language = "zh"
    is_adult = True
    can_search = True
    chapter_body_selector = ".read-content"

    def search(self, query: str) -> Iterable[SearchResult]:
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for page in range(1, 11):
            url = f"{self.scraper.origin.rstrip('/')}/search.html?q={quote(query)}&f=all&p={page}"
            soup = self.scraper.get_soup(url)
            items = soup.select(".list-group .list-group-item")
            if not items:
                break
            for item in items:
                a = item.select_one("h5 a[href]")
                if not a:
                    continue
                href = str(a["href"])
                if href in seen:
                    continue
                seen.add(href)
                title = re.sub(r"^\d+\.\s*", "", a.text)
                status = item.select_one("small")
                author = item.select_one("p.text-muted a")
                info = " · ".join(
                    x
                    for x in [
                        author.text if author else "",
                        status.text if status else "",
                    ]
                    if x
                )
                results.append(
                    SearchResult(
                        title=title,
                        url=self.absolute_url(href),
                        info=info,
                    )
                )
        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self.scraper.get_soup(novel.url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one(".novel_title") or soup.select_one(".mu_h1 h1")
        novel.title = title.text if title else ""
        logger.info("Novel title: %s", novel.title)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author = soup.select_one(".novel_info a[href*='f=author']") or soup.select_one(
            ".infos a[href^='/search/']"
        )
        if author:
            novel.author = author.text

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        # "状 态：连载中" (ongoing) or "完结" style value in the info block
        for p in soup.select(".novel_info p"):
            parts = re.split(r"[：:]", p.text, maxsplit=1)
            if len(parts) == 2 and parts[0].replace(" ", "") == "状态":
                value = parts[1]
                if "连载" in value or "未" in value:
                    novel.status = NovelStatus.ongoing.value
                elif "完" in value:
                    novel.status = NovelStatus.completed.value

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        img = soup.select_one(".box_intro .pic img")
        if img:
            cover = img.get("data-src") or img.get("src") or ""
            if cover and "01.png" not in cover:
                novel.cover_url = self.absolute_url(cover)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        synopsis = soup.select_one(".jianjie > p")
        if synopsis:
            novel.synopsis = synopsis.get_text("\n", strip=True)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        tags: List[str] = []
        for a in soup.select(".novel_info a[href^='/lists/']"):
            tags.append(a.text)
        for a in soup.select(".tags_list a"):
            tags.append(a.text.lstrip("#").strip())
        novel.tags = list(dict.fromkeys(tag for tag in tags if tag))

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        id_match = re.search(r"/novel/(\d+)\.html", novel.url)
        if not id_match:
            raise LNException(f"No novel id in URL: {novel.url}")
        novel_id = id_match.group(1)
        toc = self.scraper.get_soup(
            f"{self.scraper.origin.rstrip('/')}/other/chapters/id/{novel_id}.html"
        )
        seen: Set[str] = set()
        for a in toc.select("ul.mulu_list a[href^='/book/']"):
            href = str(a["href"])
            if href in seen:
                continue
            seen.add(href)
            novel.add_chapter(
                title=a.text,
                url=self.absolute_url(href),
            )
        logger.info("Chapters: %d", len(novel.chapters))

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            chapter.body = ""
            return
        soup.decompose("#user_ad, script, style")
        _drop_junk_paragraphs(soup)
        self.cleaner.clean_contents(soup)
        chapter.body = str(soup)
