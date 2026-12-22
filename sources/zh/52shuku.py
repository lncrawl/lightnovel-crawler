from html import escape
import logging
import re
from typing import Iterable, List, Set
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)

SITE = "https://www.52shuku.net"
PAGE_RE = re.compile(r"_(\d+)\.html$")
CHAPTER_MARK = re.compile(r"第[\d一二三四五六七八九十百千]+章")
PROMO_RE = re.compile(
    r"^(上一页|下一页|目录|首页|尾页)$"
    r"|^(?=.{0,120}$).*(52shuku|52书库|本站).*(收藏|推荐|网址|来源)"
    r"|^(?=.{0,120}$).*52shuku\.net"
)


class Shuku52Crawler(SoupTemplate):
    base_url = [
        "https://www.52shuku.net",
    ]
    language = "zh"
    has_mtl = False
    can_search = True
    chapter_body_selector = "article.article-content"

    def search(self, query: str) -> Iterable[SearchResult]:
        """Site search, paginated with &p=N; stops when a page adds nothing new."""
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for page in range(1, 21):
            soup = self.scraper.get_soup(f"{SITE}/so/search.php?q={quote(query)}&p={page}")
            found = 0
            for a in soup.select("article.excerpt header h2 a[href]"):
                url = self.absolute_url(a["href"])
                if not url or url in seen:
                    continue
                seen.add(url)
                found += 1
                title = re.sub(r"^\d+\.\s*", "", a.text)
                results.append(SearchResult(title=title, url=url, info=""))
            if not found:
                break
        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        novel.url = re.sub(r"_\d+\.html$", ".html", novel.url)
        logger.info("Visiting %s", novel.url)
        return self.scraper.get_soup(novel.url)

    def _content(self, soup: PageSoup) -> PageSoup:
        return soup.select_one("article.article-content")

    def _content_text(self, soup: PageSoup) -> str:
        container = self._content(soup)
        text = container.get_text("\n", strip=True) if container else ""
        return text.replace("　", " ")

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        # Titles look like "书名_作者【完结】".
        h1 = soup.select_one("h1")
        raw_title = require(h1.text if h1 else "", "novel title", novel.url)
        name, _, _tail = raw_title.partition("_")
        novel.title = name.strip() or raw_title

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        h1 = soup.select_one("h1")
        raw_title = h1.text if h1 else ""
        _name, _, tail = raw_title.partition("_")
        tail_plain = re.sub(r"【[^】]*】", "", tail).strip()
        if tail_plain:
            novel.author = tail_plain
            return
        match = re.search(r"作者[：:]\s*([^\s【：:]+)", self._content_text(soup))
        if match:
            novel.author = match.group(1).strip()

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        h1 = soup.select_one("h1")
        raw_title = h1.text if h1 else ""
        text = self._content_text(soup)
        if "完结" in raw_title or "完結" in raw_title or "完结" in text[:300]:
            novel.status = NovelStatus.completed.value
        elif "连载" in raw_title or "連載" in raw_title or "连载" in text[:300]:
            novel.status = NovelStatus.ongoing.value
        else:
            novel.status = NovelStatus.unknown.value

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        syn_text = self._synopsis_text(self._content_text(soup))
        if syn_text:
            novel.synopsis = syn_text

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        container = self._content(soup)
        tags: List[str] = []
        if container:
            tags = [a.text for a in container.select("a[href*='/tuijian/']")]
        novel.tags = list(dict.fromkeys(tag for tag in tags if tag))

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        og = soup.select_one("meta[property='og:image']")
        if og and og.get("content"):
            novel.cover_url = self.absolute_url(og["content"])

    @staticmethod
    def _synopsis_text(text: str) -> str:
        """Blurb block: after the "书名》作者：X【完结】 文案：" header, before the topic line,
        the tips, the reading buttons, the reader-page list or the promo footer."""
        cut = len(text)
        match = CHAPTER_MARK.search(text)
        if match:
            cut = min(cut, match.start())
        for marker in ("本站内容来源", "所属专题", "Tips：", "开始阅读"):
            index = text.find(marker)
            if index != -1:
                cut = min(cut, index)
        head = text[:cut]
        head = re.sub(r"^\s*小说简介[：:]\s*", "", head)
        head = re.sub(r"^\s*《[^》]*》[^\n]*?文案[：:]\s*", "", head)
        lines = [line.strip() for line in head.split("\n") if line.strip()]
        return "\n".join(lines)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        page_nums = []
        for a in soup.select("ul.list li.mulu a[href]"):
            match = PAGE_RE.search(str(a.get("href") or ""))
            if match:
                page_nums.append(int(match.group(1)))
        if not page_nums:
            raise LNException(f"Missing chapter list at {novel.url}")
        base = novel.url[: -len(".html")]
        last = max(page_nums)
        novel.add_volume(id=1)
        for index, number in enumerate(range(2, last + 1), 1):
            novel.add_chapter(
                volume=1,
                title=f"第{index}页",
                url=f"{base}_{number}.html",
            )
        logger.info("Found %d chapters", len(novel.chapters))

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            logger.warning("Chapter body not found: %s", chapter.url)
            chapter.body = ""
            return
        soup.decompose(
            "script, style, ins, iframe, noscript, .adsbygoogle, div.txtad, [class*='advert']"
        )
        # Site footer paragraph after the text: "传送门： 排行榜单 | <genres> | <author>".
        for p in soup.find_all("p"):
            text = p.text
            if text.startswith("传送门") and ("排行榜单" in text or "|" in text):
                p.decompose()

        parts: List[str] = []
        if soup.tag:
            for text in soup.tag.stripped_strings:
                text = text.replace("　", " ").strip()
                if not text or PROMO_RE.search(text):
                    continue
                parts.append(text)
        chapter.body = "".join(f"<p>{escape(part)}</p>" for part in parts)
