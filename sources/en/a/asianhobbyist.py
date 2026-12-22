import html
import logging
import re
from typing import Dict, Iterable, List
from urllib.parse import urlencode

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.core.models import parse_status
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

# Scan running heads ("Kampfer – Volume 4") copied into the chapter text from
# the printed book.
_SCAN_LINE_RE = re.compile(r"^.{1,80}\s[–-]\sVolume\s\d+(?:\.\d+)?$")

# Page numbers copied from the printed book. Only dropped as the first or last
# paragraph of a chapter, so dialogue such as "7" or "1984" is kept.
_PAGE_NUMBER_RE = re.compile(r"^\d{1,4}$")

# Labelled lines of the series description that are not part of the blurb.
_META_LINE_RE = re.compile(r"^(?:Author|Illustrator|Status|Type|Genres?|Tags?)\s*:", re.IGNORECASE)


def _drop_scan_noise(root: PageSoup) -> None:
    paragraphs = root.select("p")
    for index, p in enumerate(paragraphs):
        text = p.get_text(" ", strip=True)
        is_edge = index in (0, len(paragraphs) - 1)
        if _SCAN_LINE_RE.match(text) or (is_edge and _PAGE_NUMBER_RE.match(text)):
            p.decompose()


def _synopsis_html(text: str) -> str:
    blurb = re.split(r"\bTags\s*:", text, maxsplit=1)[0]
    if re.search(r"\bSynopsis\s*:", blurb):
        blurb = re.split(r"\bSynopsis\s*:", blurb, maxsplit=1)[1]
    lines = [
        line.strip()
        for line in blurb.split("\n")
        if line.strip() and not _META_LINE_RE.match(line.strip())
    ]
    if lines and re.match(r"^The Synopsis is\s*:?$", lines[0], re.IGNORECASE):
        lines = lines[1:]
    return "".join(f"<p>{html.escape(line, quote=False)}</p>" for line in lines)


class AsianHobbyistCrawler(Crawler):
    base_url = "https://www.asianhobbyist.com/"
    language = "en"
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self._home()}?{urlencode({'s': query})}")
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select('a[href*="/series/"]'):
            href = str(a.get("href") or "")
            if not re.match(r"^https?://[^/]+/series/[^/]+/?$", href):
                continue
            url = self.absolute_url(href)
            title = a.get_text(" ", strip=True)
            if not title or url in seen:
                continue
            seen.add(url)
            card = a.closest(".vote-novel") or a.closest("li")
            cover = image_url(self, card.select_one("img")) if card else ""
            results.append(SearchResult(title=title, url=url, cover=cover))
        return results[:20]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        title = soup.select_one(".entry-title") or soup.select_one("h1")
        if title:
            novel.title = title.get_text(strip=True)
        logger.info("Novel title: %s", novel.title)

        cover = soup.select_one(".thumb img") or soup.select_one(".background img")
        if cover:
            novel.cover_url = self.absolute_url(
                str(cover.get("data-src") or cover.get("src") or "")
            )
        logger.info("Novel cover: %s", novel.cover_url)

        description = soup.select_one(".description")
        if description:
            text = description.get_text("\n", strip=True)

            author = re.search(r"\bAuthor\s*:\s*([^\n]+)", text)
            if author:
                novel.author = author.group(1).strip()

            edition = re.search(r"\bType\s*:\s*([^\n]*?)[ \t]*(?:Genres\s*:|$)", text, re.MULTILINE)
            if edition and edition.group(1).strip():
                novel.edition = edition.group(1).strip()

            status = re.search(r"\bStatus\s*:\s*([^\n]+)", text)
            if status:
                novel.status = (
                    parse_status(status.group(1).strip().lower()) or NovelStatus.unknown.value
                )

            novel.synopsis = _synopsis_html(text)

            genres = re.search(
                r"\bGenres\s*:\s*([^\n]*?)[ \t]*(?:\bSynopsis\s*:|$)",
                text,
                re.MULTILINE,
            )
            if genres:
                novel.genres = [tag.strip() for tag in genres.group(1).split(",") if tag.strip()]
            tags = re.search(r"\bTags\s*:\s*([^\n]+)", text)
            if tags:
                novel.tags = [tag.strip() for tag in tags.group(1).split(",") if tag.strip()]
        logger.info("Novel author: %s", novel.author)

        # The chapter table lists every chapter, even when a chapter URL does
        # not share the series slug.
        links: List[PageSoup] = list(soup.select(".tableBody a[href]"))
        if not links:
            slug = novel.url.rstrip("/").split("/")[-1]
            pattern = re.compile(rf"^https?://[^/]+/{re.escape(slug)}/[^/]+/?$")
            links = [a for a in soup.select("a[href]") if pattern.match(str(a.get("href") or ""))]

        chapters: Dict[str, str] = {}
        for a in links:
            href = str(a.get("href") or "")
            link_text = a.get_text(" ", strip=True)
            if not link_text or link_text.lower().startswith("read "):
                continue
            chapters[self.absolute_url(href)] = link_text

        for url, title_text in chapters.items():
            novel.add_chapter(title=title_text, url=url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        contents = soup.select_one(".entry-content") or soup.select_one("article")
        if contents:
            _drop_scan_noise(contents)
        chapter.body = self.cleaner.extract_contents(contents)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
