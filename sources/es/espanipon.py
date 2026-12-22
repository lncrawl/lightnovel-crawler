"""Espanipon (novelasligeras.com) — Spanish fan translations on Blogger."""

import logging
import re
from typing import Any, Iterable, List, Optional, Set, Tuple
from urllib.parse import quote

from bs4.element import NavigableString

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

POST_URL_RE = re.compile(r"/20\d{2}/\d{2}/")
CHAPTER_TEXT_RE = re.compile(
    r"(?i)\b(cap[ií]tulo|volumen|pr[oó]logo|ep[ií]logo|interludio|extra|parte)\b"
)
DOWNLOAD_HOST_RE = re.compile(
    r"https?://(?:[\w-]+\.)?(?:adf\.ly|mega\.nz|drive\.google\.com|mediafire\.com)/",
    re.IGNORECASE,
)
SYNOPSIS_LABEL_RE = re.compile(r"^\s*Sinopsis\s*:", re.IGNORECASE)

STATUS_MAP = {
    "en publicacion": "Ongoing",
    "en publicación": "Ongoing",
    "publicandose": "Ongoing",
    "en curso": "Ongoing",
    "finalizado": "Completed",
    "finalizada": "Completed",
    "completa": "Completed",
    "completado": "Completed",
    "terminado": "Completed",
    "en pausa": "Hiatus",
    "hiatus": "Hiatus",
    "pausado": "Hiatus",
    "finalziada": "Completed",
}


class EspaniponCrawler(SoupTemplate):
    base_url = [
        "https://www.novelasligeras.com/",
        "https://novelasligeras.com/",
    ]
    language = "es"
    can_search = True

    @staticmethod
    def _meta(soup: PageSoup, name: str) -> str:
        tag = soup.select_one(f'meta[property="{name}"]')
        return str(tag.get("content") or "").strip() if tag else ""

    @staticmethod
    def _body(soup: PageSoup) -> PageSoup:
        return soup.select_one("div.post-body.entry-content") or soup.select_one("div.post-body")

    @staticmethod
    def _synopsis_label(body: PageSoup) -> Optional[Any]:
        if not body.tag:
            return None
        return body.tag.find(string=SYNOPSIS_LABEL_RE)

    def _chapter_anchors(
        self, body: PageSoup, novel_url: str, label: Optional[Any] = None
    ) -> List[Tuple[str, str]]:
        anchors: List[Tuple[str, str]] = []
        seen: Set[str] = set()
        novel_url = novel_url.rstrip("/")
        if label is not None:
            raw_links = label.find_all_next("a", href=True)
            links = [PageSoup(tag) for tag in raw_links]
        else:
            links = body.select("a[href]")
        for a in links:
            href = self.absolute_url(a.get("href"))
            if (
                not href
                or href.rstrip("/") == novel_url
                or href in seen
                or DOWNLOAD_HOST_RE.match(href)
            ):
                continue
            text = a.get_text(" ", strip=True)
            if POST_URL_RE.search(href) or CHAPTER_TEXT_RE.search(text):
                seen.add(href)
                anchors.append((text, href))
        dated = [x for x in anchors if POST_URL_RE.search(x[1])]
        return dated or anchors

    def _feed_chapters(self, title: str, novel_url: str) -> List[Tuple[str, str]]:
        if not title:
            return []
        base = self.scraper.origin.rstrip("/")
        url = f"{base}/feeds/posts/default?alt=json&q={quote(title)}&max-results=500"
        data = self.scraper.get_json(url) or {}
        entries = (data.get("feed") or {}).get("entry") or []
        chapters: List[Tuple[str, str]] = []
        needle = title.lower()
        novel_url = novel_url.rstrip("/")
        for entry in entries:
            entry_title = ((entry.get("title") or {}).get("$t") or "").strip()
            if needle not in entry_title.lower():
                continue
            alt = next(
                (
                    link["href"]
                    for link in entry.get("link") or []
                    if link.get("rel") == "alternate"
                ),
                None,
            )
            if alt and alt.rstrip("/") != novel_url:
                chapters.append((entry_title, alt))
        return chapters

    def _synopsis(
        self,
        body: PageSoup,
        chapter_urls: Set[str],
        label: Optional[Any] = None,
    ) -> str:
        parts: List[str] = []
        if not body.tag:
            return ""
        nodes = (
            list(label.find_all_next(string=True))
            if label is not None
            else list(body.tag.find_all(string=True))
        )
        for node in nodes:
            if not isinstance(node, NavigableString):
                continue
            parent = node.parent
            if parent is not None and getattr(parent, "name", "") == "a" and parent.get("href"):
                href = self.absolute_url(str(parent.get("href") or ""))
                if href in chapter_urls or DOWNLOAD_HOST_RE.match(href):
                    break
            text = str(node).strip()
            if text:
                parts.append(text)
        return re.sub(r"\s+", " ", " ".join(parts)).strip()

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        soup = self.scraper.get_soup(self.absolute_url(novel.url))
        body = self._body(soup)
        if not body:
            raise LNException("No novel content found on the page")

        novel.title = self._meta(soup, "og:title")
        if not novel.title:
            heading = soup.select_one("h3.post-title.entry-title") or soup.select_one(".post-title")
            if heading:
                novel.title = heading.get_text(" ", strip=True)
        logger.info("Novel title: %s", novel.title)

        novel.cover_url = self._meta(soup, "og:image")

        novel_url = self.absolute_url(novel.url)
        label = self._synopsis_label(body)
        anchors = self._chapter_anchors(body, novel_url, label)
        if not anchors:
            anchors = self._feed_chapters(novel.title, novel_url)
        chapter_urls = {url for _, url in anchors}

        novel.synopsis = self._synopsis(body, chapter_urls, label) or self._meta(
            soup, "og:description"
        )

        raw = body.get_text("\n", strip=True)
        match = re.search(r"(?im)^\s*Autor(?:es)?\s*:\s*(.+)$", raw)
        if match:
            novel.author = match.group(1).strip()
        match = re.search(
            r"(?im)^\s*(?:Traducido por|Traductor(?:a)?|Traducci[oó]n)\s*:?\s*(.+)$",
            raw,
        )
        if match:
            novel.translators = [match.group(1).strip()]
        match = re.search(r"(?im)^\s*G[ée]nero\s*:\s*(.+)$", raw)
        if match:
            genres = [g.strip(" .") for g in match.group(1).split(",")]
            novel.genres = [g for g in genres if g]
            novel.tags = list(novel.genres)
        match = re.search(r"(?im)^\s*Estado\s*:\s*(.+)$", raw)
        if match:
            novel.status = STATUS_MAP.get(match.group(1).strip().lower(), "Unknown")
        logger.info("Novel author: %s", novel.author)

        for index, (title, url) in enumerate(anchors, start=1):
            novel.add_chapter(
                id=index,
                title=title or f"Capítulo {index}",
                url=url,
            )
        logger.info("Found %d chapters", len(novel.chapters))

        if novel.chapters:
            try:
                chapter_soup = self.scraper.get_soup(self.absolute_url(novel.chapters[0].url))
                labels = [
                    a.get_text(" ", strip=True)
                    for a in chapter_soup.select('a[rel="tag"]')
                    if a.get_text(strip=True)
                ]
                if labels:
                    novel.genres = labels
                    novel.tags = list(labels)
            except Exception as error:
                logger.debug("Failed to read genres: %s", error)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = self._body(soup)
        chapter.body = self.cleaner.extract_contents(body) if body else ""

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        first = query[0].lower()
        if not first.isalpha():
            page = "listado-de-novelas"
        elif first == "a":
            page = "biblioteca"
        else:
            page = f"listado-de-novelas-{first}"
        try:
            soup = self.scraper.get_soup(f"{self.scraper.origin.rstrip('/')}/p/{page}.html")
        except Exception as error:
            logger.debug("Catalogue lookup failed: %s", error)
            return []
        body = self._body(soup) or soup
        needle = query.lower()
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for a in body.select("a[href]"):
            href = str(a.get("href") or "")
            if "novelasligeras.com" not in href or "/p/" not in href:
                continue
            url = self.absolute_url(href)
            title = a.get_text(" ", strip=True)
            if not title or url in seen:
                continue
            if needle not in title.lower() and needle not in href.lower():
                continue
            seen.add(url)
            row = next(a.parents("tr"), PageSoup())
            cover = image_url(self, row.select_one("img") if row else PageSoup())
            results.append(SearchResult(title=title, url=url, info="", cover=cover))
            if len(results) >= 10:
                break
        return results
