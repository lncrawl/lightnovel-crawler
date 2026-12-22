import logging
import re
from typing import List
from urllib.parse import quote_plus

from bs4.element import NavigableString

from lncrawl.core import Chapter, CrawlerTemplate, Novel, PageSoup, SearchResult
from lncrawl.utils.source_tools import image_url, require

logger = logging.getLogger(__name__)

# Some chapters carry a novelFire.net credit inside an obfuscated tag (<nf94b2>).
_WATERMARK_RE = re.compile(r"n[oô]velfire(?:\.net)?", re.IGNORECASE)


def _strip_watermark(root: PageSoup) -> None:
    tag = root.tag
    if tag is None:
        return
    for text in tag.find_all(string=_WATERMARK_RE):
        holder = text.parent
        if holder is None:
            continue
        raw = str(text)
        remainder = _WATERMARK_RE.sub("", raw).strip()
        if len(raw) < 200 and len(remainder) < len(raw) / 2:
            # Short node that is mostly watermark: drop the whole node.
            text.extract()
        else:
            # Story text shares the node: drop only the matched span.
            text.replace_with(NavigableString(_WATERMARK_RE.sub("", raw)))
        if holder.name != "p" and not holder.get_text(strip=True):
            holder.decompose()


class IndowebnovelCrawler(CrawlerTemplate):
    base_url = "https://indowebnovel.id/"
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def search(self, query: str) -> List[SearchResult]:
        soup = self.scraper.get_soup(f"{self._home()}?s={quote_plus(query)}")

        results: List[SearchResult] = []
        for item in soup.select("div.flexbox2-item"):
            a = item.select_one("a[href*='/series/']")
            if not a:
                continue
            title_tag = item.select_one("div.flexbox2-title span")
            title = str(
                a.get("title")
                or (title_tag.get_text(strip=True) if title_tag else a.get_text(strip=True))
            )
            results.append(
                SearchResult(
                    title=title.strip(),
                    url=self.absolute_url(a["href"]),
                    cover=image_url(self, item.select_one("div.flexbox2-thumb img")),
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        possible_title = require(soup.select_one("div.series-title"), "novel title", novel.url)
        h2 = possible_title.select_one("h2")
        novel.title = (h2 or possible_title).get_text(strip=True)
        logger.info("Novel title: %s", novel.title)

        novel.author = ""
        for item in soup.select("ul.series-infolist li"):
            label = item.find("b")
            if label and label.get_text(strip=True).lower() == "author":
                value = item.find("span")
                novel.author = (value or item).get_text(" ", strip=True)
        logger.info("Novel author: %s", novel.author)

        novel.genres = [
            a.get_text(strip=True)
            for a in soup.select("div.series-genres a[href*='/genre/']")
            if a.get_text(strip=True)
        ]
        novel.tags = [
            a.get_text(strip=True)
            for a in soup.select("ul.series-infolist a[href*='/tag/']")
            if a.get_text(strip=True)
        ]
        logger.info("Novel tags: %s", novel.genres + novel.tags)

        possible_image = soup.select_one("div.series-thumb img")
        if possible_image:
            novel.cover_url = self.absolute_url(possible_image["src"])
        logger.info("Novel cover: %s", novel.cover_url)

        synopsis_tag = soup.select_one("div.series-synops")
        if synopsis_tag:
            novel.synopsis = synopsis_tag.get_text("\n", strip=True)
        logger.info("Novel synopsis: %s", novel.synopsis)

        chapters = soup.select("div.series-chapter ul li a")
        chapters.reverse()

        for a in chapters:
            novel.add_chapter(
                url=self.absolute_url(a["href"], page_url=novel.url),
                title=self._chapter_title(a, novel.title),
            )

    def _chapter_title(self, link: PageSoup, novel_title: str) -> str:
        # The link holds "<series> – Chapter N <language>" and a date <span>.
        span = link.find("span") or link
        title = re.sub(r"\s+", " ", span.get_text(" ", strip=True)).strip()
        title = re.sub(r"\s*Bahasa Indonesia$", "", title, flags=re.IGNORECASE)
        if novel_title:
            title = re.sub(r"^" + re.escape(novel_title) + r"\s*[–-]\s*", "", title)
        return title

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        content = soup.select_one("#content")
        if content:
            _strip_watermark(content)
        contents = soup.select("#content p")
        # Each <p> is already a paragraph: join them as-is (no <p> inside <p>).
        chapter.body = "".join(str(p) for p in contents if p.text.strip())
