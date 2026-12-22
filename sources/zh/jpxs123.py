import html
import logging
import re
from typing import Iterable, List, Set

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

ENCODING = "gb18030"


class JpXs123Crawler(SoupTemplate):
    base_url = [
        "https://jpxs123.cc/",
        "https://jpxs123.top/",
    ]
    language = "zh"
    can_search = True

    def search(self, query: str) -> Iterable[SearchResult]:
        response = self.scraper.submit_form(
            f"{self.scraper.origin.rstrip('/')}/e/search/indexsearch.php",
            data={
                "keyboard": query.encode("gb18030", "ignore"),
                "show": "title",
                "classid": "0",
            },
        )
        soup = self.scraper.make_soup(response, encoding=ENCODING)
        page_url = str(getattr(response, "url", "") or "")
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for h3 in soup.select(".bk_right h3"):
            a = h3.select_one("a[href]")
            if not a:
                continue
            url = self.absolute_url(a["href"], page_url=page_url or None)
            if url in seen:
                continue
            seen.add(url)
            container = h3.parent
            labels = container.select("label.size, label.date") if container else []
            info = " | ".join(label.text for label in labels)
            card = h3.closest(".bk")
            result = SearchResult(title=a.text, url=url, info=info)
            if card:
                cover = image_url(self, card.select_one(".pic img"), page_url=page_url or None)
                if cover:
                    result["cover"] = cover
            results.append(result)
        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self.scraper.get_soup(novel.url, encoding=ENCODING)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        h1 = soup.select_one(".infos h1")
        if not h1:
            raise LNException(f"Novel title not found: {novel.url}")
        raw_title = h1.text
        novel.title = re.sub(
            r"\s*[（(](全本|连载|完结|\d+\s*-\s*\d+)[)）]\s*$", "", raw_title
        ).strip()
        logger.info("Novel title: %s", novel.title)

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        h1 = soup.select_one(".infos h1")
        if h1 and "全本" in h1.text:
            novel.status = NovelStatus.completed.value

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author_link = soup.select_one(".date span a")
        if author_link:
            novel.author = author_link.text
        logger.info("Novel author: %s", novel.author)

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one(".book_info .pic img")
        if cover and cover.get("src"):
            novel.cover_url = self.absolute_url(cover["src"])

    @staticmethod
    def _intro_lines(soup: PageSoup) -> List[str]:
        intro = soup.select_one(".book_info .infos > p")
        if not intro:
            return []
        return [
            line.strip() for line in intro.get_text("\n", strip=True).split("\n") if line.strip()
        ]

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        tags: List[str] = []
        crumbs = soup.select(".readTop a[href]")
        if len(crumbs) >= 2:
            tags.append(crumbs[1].text)
        for line in self._intro_lines(soup):
            if line.startswith("标签："):
                for tag in re.split(r"[,，]", line[len("标签：") :]):
                    tag = tag.strip()
                    if tag:
                        tags.append(tag)
        novel.tags = list(dict.fromkeys(tags))

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        aliases: List[str] = []
        for line in self._intro_lines(soup):
            if line.startswith("别名："):
                alias = line[len("别名：") :].strip()
                if alias:
                    aliases.append(alias)
        if aliases:
            novel.alternative_titles = aliases

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        lines = self._intro_lines(soup)
        if not lines:
            return
        synopsis_lines: List[str] = []
        # Some pages have no "简介：" label: the untagged lines are the blurb.
        has_label = any(line.startswith("简介：") for line in lines)
        in_synopsis = not has_label
        for line in lines:
            if line.startswith("别名：") or line.startswith("标签："):
                continue
            if line.startswith("简介："):
                in_synopsis = True
                text = line[len("简介：") :].strip()
                if text:
                    synopsis_lines.append(text)
            elif in_synopsis:
                synopsis_lines.append(line)
        novel.synopsis = "".join(f"<p>{html.escape(s)}</p>" for s in synopsis_lines)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        book_id = re.search(r"/(\d+)\.html$", novel.url)
        if not book_id:
            raise LNException(f"Unexpected novel URL: {novel.url}")
        chapter_re = re.compile(rf"^/[a-z]+/{book_id.group(1)}/\d+\.html$")
        seen_urls: Set[str] = set()
        for a in soup.select(".book_list a[href]"):
            href = str(a.get("href") or "")
            if not chapter_re.match(href):
                continue
            url = self.absolute_url(href)
            if url in seen_urls:
                continue
            seen_urls.add(url)
            novel.add_chapter(title=a.text, url=url)
        logger.info("Found %d chapters", len(novel.chapters))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter), encoding=ENCODING)
        contents = soup.select_one(".read_chapterDetail")
        if not contents:
            logger.warning("Chapter body not found: %s", chapter.url)
            chapter.body = ""
            return
        contents.decompose(
            "script, noscript, iframe, ins, style, .ad, .ads, .adbox, [class*='adv']"
        )
        chapter.body = self.cleaner.extract_contents(contents)
