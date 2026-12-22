"""ranobe.me - Russian reader of translated Chinese light novels.

Custom PHP site rendered as static HTML. Search is
``/index.php?section=search&str=<q>``. Novel pages (``/ranobe<id>``) carry the
metadata and the complete chapter list inline; chapter bodies are
``/ranobe<id>/<n>``.
"""

import logging
import re
from typing import Any, Dict, Iterable, List

from bs4 import Tag
from bs4.element import NavigableString

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_NOVEL_PATH_RE = re.compile(r"^/ranobe\d+$")
_AGE_RE = re.compile(r"^\d+\+$")


class RanobeMeCrawler(SoupTemplate):
    base_url = "https://ranobe.me/"
    language = "ru"
    has_mtl = False
    can_search = True

    # -- helpers ------------------------------------------------------- #

    def _cards(self, soup: PageSoup, page_url: str) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for anchor in soup.select(".FicTable_Title a[href]"):
            href = anchor.get("href") or ""
            title = anchor.get_text(" ", strip=True)
            if not _NOVEL_PATH_RE.match(str(href)) or not title:
                continue
            url = self.absolute_url(href, page_url=page_url)
            if url in seen:
                continue
            seen.add(url)
            card = anchor.closest(".FicTable")
            cover = (
                image_url(self, card.select_one(".FicTable_Cover img"), page_url=page_url)
                if card
                else ""
            )
            results.append(
                SearchResult(
                    title=title,
                    url=url,
                    cover=cover,
                )
            )
        return results

    def _info_rows(self, soup: PageSoup) -> Dict[str, PageSoup]:
        rows: Dict[str, PageSoup] = {}
        for row in soup.select(".FicHeadRight .tr"):
            label = row.select_one(".title")
            content = row.select_one(".content")
            if not label or not content:
                continue
            key = label.get_text(" ", strip=True).rstrip(":").strip()
            rows[key] = content
        return rows

    @staticmethod
    def _is_tag_link(node: Any) -> bool:
        return (
            isinstance(node, Tag)
            and node.name == "a"
            and (str(node.get("href") or "")).startswith("/catalog/tag/")
        )

    @classmethod
    def _is_cloud_node(cls, node: Any) -> bool:
        """True when the node holds only tag links, "#" labels and whitespace."""
        if isinstance(node, NavigableString):
            return node.strip() in ("", "#")
        if not isinstance(node, Tag):
            return False
        if node.name == "br" or cls._is_tag_link(node):
            return True
        return (
            node.name in ("span", "p", "div")
            and bool(node.contents)
            and all(cls._is_cloud_node(child) for child in node.contents)
        )

    @classmethod
    def _drop_tag_block(cls, synopsis: Tag) -> List[str]:
        """Cut the trailing "#" tag cloud from the summary and return its tag names."""
        children = list(synopsis.contents)
        start = len(children)
        for i in range(len(children) - 1, -1, -1):
            if not cls._is_cloud_node(children[i]):
                break
            start = i
        run = [node for node in children[start:] if isinstance(node, Tag)]
        names: List[str] = []
        for node in run:
            links = [node] if cls._is_tag_link(node) else node.select("a[href^='/catalog/tag/']")
            names += [a.get_text(" ", strip=True) for a in links if a.get_text(strip=True)]
        if not names:
            return []
        for child in children[start:]:
            child.extract()
        return names

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        url = f"{self.scraper.origin}index.php"
        soup = self.scraper.get_soup(url, params={"section": "search", "str": query})
        return self._cards(soup, url)

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        novel.edition = "Light Novel"
        soup = self.scraper.get_soup(novel.url)

        heading = soup.select_one("#site-content-center h1")
        if heading:
            novel.title = heading.get_text(" ", strip=True)

        rows = self._info_rows(soup)

        titles_row = rows.get("Названия ранобэ")
        if titles_row:
            names = [
                line.strip()
                for line in titles_row.get_text("\n", strip=True).split("\n")
                if line.strip() and line.strip() != novel.title
            ]
            novel.alternative_titles = names

        author_row = rows.get("Автор")
        if author_row:
            authors = [a.get_text(" ", strip=True) for a in author_row.select("a")]
            if not authors:
                authors = [author_row.get_text(" ", strip=True)]
            novel.author = ", ".join(a for a in authors if a)

        genres_row = rows.get("Жанры")
        tags: List[str] = []
        if genres_row:
            # The age rating ("16+") sits in the genre row; it is not a genre.
            tags = [
                a.get_text(" ", strip=True)
                for a in genres_row.select("a")
                if a.get_text(strip=True) and not _AGE_RE.match(a.get_text(strip=True))
            ]

        cover = soup.select_one(".FicCover img")
        if cover:
            src = cover.get("data-src") or cover.get("src")
            if src:
                novel.cover_url = self.absolute_url(src, page_url=novel.url)

        synopsis = soup.select_one("div.summary_text_fic3 div[id^=summary_]")
        if synopsis:
            raw = synopsis.tag
            if raw:
                tags += self._drop_tag_block(raw)
            novel.synopsis = self.cleaner.extract_contents(synopsis)

        if tags:
            novel.tags = list(dict.fromkeys(tags))

        # No status field is published; the site lists ongoing novels only.
        novel.status = NovelStatus.ongoing.value

        self._read_chapters(soup, novel)

    def _read_chapters(self, soup: PageSoup, novel: Novel) -> None:
        for anchor in soup.select("ul.FicContents li .FicContentsChapterName a[href]"):
            novel.add_chapter(
                title=anchor.get_text(" ", strip=True),
                url=self.absolute_url(anchor["href"], page_url=novel.url),
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        container = soup.select_one("div.chapter")
        if not container:
            chapter.body = ""
            return
        paragraphs: List[str] = []
        for p in container.select("p.fict"):
            if not p.get_text(strip=True):
                continue
            paragraphs.append(f"<p>{p.inner_html}</p>")
        chapter.body = "\n".join(paragraphs)
