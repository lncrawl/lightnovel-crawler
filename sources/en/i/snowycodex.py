import re
from typing import Iterable, List
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import drop_matching, require

# Chapter footer nav line, not part of the text.
_NAV_RE = r"^\s*Previous Chapter \u2207 Table of Content \u2207 Next Chapter\s*$"


class SnowyCodexCrawler(SoupTemplate):
    base_url = "https://snowycodex.com/"
    can_search = True

    novel_title_selector = ".entry-content h2"
    novel_cover_selector = ".entry-content img"
    novel_synopsis_selector = ".entry-content p"
    chapter_list_selector = ".entry-content a[href*='/chapter']"
    chapter_body_selector = ".entry-content"

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            {
                ".wpulike",
                ".sharedaddy",
                ".wpulike-default",
                '[style="text-align:center;"]',
            }
        )
        self.cleaner.bad_tag_text_pairs.update(
            {
                "p": r"[\u4E00-\u9FFF]+",
            }
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}novels/")
        query = query.lower()
        found = 0
        for a in soup.select("a[href]"):
            title = a.text.strip()
            href = a.get("href")
            path = urlparse(href).path
            if not title or path.count("/") != 3 or not path.startswith("/novels/"):
                continue
            if path == "/novels/oneshots/":
                continue
            if query in title.lower():
                yield SearchResult(title=title, url=self.absolute_url(href))
                found += 1
                if found >= 10:
                    return

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        tag = require(soup.select_one(self.novel_title_selector) or None, "novel title")
        novel.title = tag.text.strip()

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.find("strong", string="Author:")
        if not tag or not tag.tag:
            return
        node = tag.tag.next_sibling
        if node is None:
            return
        if hasattr(node, "get_text"):
            novel.author = node.get_text(" ", strip=True)
        else:
            novel.author = str(node).strip()

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        # The blurb is the paragraphs after "Summary:" up to the next "Label:" line.
        label = soup.find("strong", string=re.compile(r"^\s*Summary:"))
        if not label or not label.parent:
            return
        parent = label.parent
        paragraphs: List[str] = []
        parent_text = parent.get_text(" ", strip=True)
        inline = re.sub(r"^\s*Summary:\s*", "", parent_text, count=1).strip()
        if inline:
            paragraphs.append(inline)
        sibling = parent.next_sibling
        while sibling:
            if sibling.name == "p":
                children = [
                    c for c in sibling.contents if not (isinstance(c, str) and not c.strip())
                ]
                first = children[0] if children else None
                if (
                    first is not None
                    and not isinstance(first, str)
                    and first.name == "strong"
                    and first.get_text(strip=True).endswith(":")
                ):
                    break
                text = sibling.get_text(" ", strip=True)
                if text:
                    paragraphs.append(text)
            sibling = sibling.next_sibling
        novel.synopsis = "\n\n".join(paragraphs)

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.find("strong", string=re.compile(r"^Tags"))
        if not tag or not tag.parent:
            return
        value = tag.parent.get_text(" ", strip=True).split(":", 1)[-1]
        novel.genres = [part.strip() for part in re.split(r"[,;]+", value) if part.strip()]

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        content = soup.select_one(".entry-content")
        if not content:
            return
        # The status is inside the "Status: 197 Chapters + 4 Extras (Complete)" line.
        label = content.find("strong", string=re.compile(r"^\s*Status:"))
        if not label or not label.parent:
            return
        value = label.parent.get_text(" ", strip=True).split(":", 1)[-1].lower()
        if "ongoing" in value:
            novel.status = NovelStatus.ongoing.value
        elif "complete" in value:
            novel.status = NovelStatus.completed.value
        elif "hiatus" in value:
            novel.status = NovelStatus.hiatus.value

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        super().parse_chapter_body(soup, chapter)
        chapter.body = drop_matching(chapter.body or "", _NAV_RE)
