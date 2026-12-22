import logging
import re
from typing import Any, Iterable, Iterator, Set, Tuple
from urllib.parse import quote, urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import drop_blocks, drop_matching

logger = logging.getLogger(__name__)

_CHAPTER_RE = re.compile(
    r"^\s*(?:[\u2013\u2014-]+\s*)?(?:Part\s+\d+\s+)?"
    r"(?:Chapter|Side\s+Story|Epilogue|Prologue|Bonus|Extra|S\d+\b)",
    re.IGNORECASE,
)
_LEAD_RE = re.compile(r"^[\s\u2013\u2014-]+")
# The bookmark widget, once its class is gone: its text is split over three paragraphs.
_BOOKMARK_RE = re.compile(
    r"^(?:Bookmark \(\s*\d*\s*\)|Please login to bookmark(?: Close)?|No account yet\? Register)$"
)
_LABEL_STOP = r"(?=(?:Author|Translator|Synopsis|Description|Release(?: rate)?|Artist|Editor):|Table of Contents|Bookmark\b)"


def _is_nav_bar(text: str) -> bool:
    return "Previous Chapter" in text and "Next Chapter" in text and len(text) < 120


def _is_nav_bar_el(tag: PageSoup) -> bool:
    # Innermost element only: a container also holding story text is kept.
    if not _is_nav_bar(tag.get_text(" ", strip=True)):
        return False
    return not any(_is_nav_bar(d.get_text(" ", strip=True)) for d in tag.find_all(True))


def _strip_site_lines(body: str) -> str:
    body = drop_blocks(body, lambda text, tag: _is_nav_bar(text))
    return drop_matching(body, _BOOKMARK_RE, max_length=60)


class EatApplePiesCrawler(Crawler):
    base_url = "https://eatapplepies.com/"
    language = "en"
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    @property
    def _api(self) -> str:
        return f"{self._home()}wp-json/wp/v2"

    @staticmethod
    def _slug(url: str) -> str:
        return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]

    @staticmethod
    def _plain(html: str) -> str:
        return re.sub(
            r"\s+",
            " ",
            BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True),
        ).strip()

    @staticmethod
    def _labeled(text: str, label: str) -> str:
        match = re.search(rf"{label}:\s*(.+?)\s+{_LABEL_STOP}", text, re.IGNORECASE)
        if not match:
            match = re.search(rf"{label}:\s*(.+)$", text, re.IGNORECASE)
        return match.group(1).strip() if match else ""

    def _page(self, slug: str) -> Any:
        data = self.scraper.get_json(f"{self._api}/pages?slug={quote(slug)}")
        return data[0] if isinstance(data, list) and data else None

    def _chapter_links(self, soup: BeautifulSoup, seen: Set[str]) -> Iterator[Tuple[str, str]]:
        home = self._home()
        for a in soup.select("a[href]"):
            href = str(a["href"])
            if not href.startswith(home) or "wp-login" in href or href in seen:
                continue
            text = a.get_text(" ", strip=True)
            if not _CHAPTER_RE.match(text):
                continue
            seen.add(href)
            yield _LEAD_RE.sub("", text), href

    def search(self, query: str) -> Iterable[SearchResult]:
        data = self.scraper.get_json(
            f"{self._api}/search?search={quote(query)}&subtype=page&per_page=10"
        )
        return [
            SearchResult(
                title=self._plain(str(item.get("title", ""))),
                url=str(item["url"]),
            )
            for item in (data if isinstance(data, list) else [])
            if isinstance(item, dict) and item.get("url")
        ]

    def read_novel(self, novel: Novel) -> None:
        page = self._page(self._slug(novel.url))
        if not page:
            raise LNException(f"Novel page not found for {novel.url!r}")

        title = page.get("title") or {}
        novel.title = re.sub(
            r"\s*Table of Contents\s*$",
            "",
            self._plain(str(title.get("rendered", ""))),
            flags=re.IGNORECASE,
        )

        media_id = page.get("featured_media")
        if media_id:
            media = self.scraper.get_json(f"{self._api}/media/{media_id}")
            if isinstance(media, dict) and media.get("source_url"):
                novel.cover_url = str(media["source_url"])

        content = page.get("content") or {}
        info_html = str(content.get("rendered", ""))
        info_soup = BeautifulSoup(info_html, "html.parser")
        text = re.sub(r"\s+", " ", info_soup.get_text(" ", strip=True))
        novel.author = self._labeled(text, "Author")
        translators = self._labeled(text, "Translator")
        if translators:
            novel.translators = [t.strip() for t in translators.split(",") if t.strip()]
        synopsis = self._labeled(text, "Synopsis") or self._labeled(text, "Description")
        if synopsis:
            novel.synopsis = synopsis

        seen: Set[str] = set()
        links = list(self._chapter_links(info_soup, seen))
        if len(links) < 2:
            toc = info_soup.select_one('a[href*="table-of-contents"]')
            if isinstance(toc, Tag):
                toc_page = self._page(self._slug(str(toc["href"])))
                if toc_page:
                    toc_content = toc_page.get("content") or {}
                    toc_soup = BeautifulSoup(str(toc_content.get("rendered", "")), "html.parser")
                    links = list(self._chapter_links(toc_soup, seen))

        volume = novel.add_volume(id=1, title="Volume 1")
        for title_text, url in links:
            novel.add_chapter(
                title=title_text or f"Chapter {len(novel.chapters) + 1}",
                url=self.absolute_url(url),
                volume=volume.id,
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        body = soup.select_one(".entry-content")
        if not body:
            chapter.body = ""
            return
        # Bookmark-login widget and the "<< Previous Chapter | Index | Next Chapter >>" bar.
        for el in body.select(".cbxwpbkmarkwrap"):
            el.decompose()
        for el in body.find_all(True):
            if _is_nav_bar_el(el):
                el.decompose()
        chapter.body = _strip_site_lines(self.cleaner.extract_contents(body))

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
