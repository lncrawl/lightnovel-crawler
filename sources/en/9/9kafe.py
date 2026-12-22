"""9kafe.com — novel eBook (EPUB) download catalog.

Each ``/book/<slug>/`` page links to a ``/download/`` index that lists one EPUB
per chapter range (or per volume).  A ``/download/<n>/`` interstitial reveals a
Google Drive ``uc?export=download`` link for that range.  Those archives are
handed to :class:`~lncrawl.templates.epub.EpubCrawler`, so the title, author,
synopsis and chapter list come straight out of the EPUB and each range becomes
one :class:`~lncrawl.core.Volume`.
"""

import hashlib
import logging
import re
from typing import Any, Iterable, List, Optional, Set, Tuple
from urllib.parse import quote

from lncrawl.core import Novel, PageSoup, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.epub import EpubCrawler

logger = logging.getLogger(__name__)

_CHUNK_RE = re.compile(r"/download/(\d+)/?$")
_VOLUME_RE = re.compile(r"vol(?:ume|umn)?\.?\s*(\d+)", re.IGNORECASE)
_DRIVE_HOSTS = ("drive.google.com", "drive.usercontent.google.com")
_FILE_HOSTS = ("mediafire.com", "dropbox.com", "pixeldrain.com", "workupload.com")


class NineKafeCrawler(EpubCrawler):
    base_url = "https://9kafe.com/"
    language = "en"
    can_search = True

    def _image_url(self, tag: Any) -> Optional[str]:
        if not tag:
            return None
        for attr in ("data-lazy-src", "data-src", "data-original", "_src", "src"):
            src = str(tag.get(attr) or "")
            if src:
                return self.absolute_url(src)
        return None

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        home = self.scraper.origin.rstrip("/") + "/"
        soup = self.scraper.get_soup(f"{home}?s={quote(query)}")
        cards = soup.select(".card-item")
        pairs: List[Tuple[PageSoup, Any]] = []
        if cards:
            for card in cards:
                pairs.append((card.select_one('a[href*="/book/"]'), card.select_one("img")))
        else:
            links = list(
                soup.select('.list-novel a[href*="/book/"]') or soup.select('a[href*="/book/"]')
            )
            pairs = [(link, None) for link in links]
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for link, img in pairs:
            if not link or not link.get("href"):
                continue
            url = self.absolute_url(link["href"])
            if url in seen:
                continue
            seen.add(url)
            text = link.text
            title, _, author = text.partition(" by ")
            results.append(
                SearchResult(
                    title=(title or text).strip(),
                    url=url,
                    info=author.strip(),
                    cover=self._image_url(img),
                )
            )
            if len(results) >= 20:
                break
        return results

    # -- metadata ------------------------------------------------------ #

    def _parse_meta(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one("h1.book-title")
        if title:
            novel.title = title.text

        author = soup.select_one(".book-author-name")
        if author:
            novel.author = author.text

        cover = soup.select_one('meta[property="og:image"]')
        if cover and cover.get("content"):
            novel.cover_url = self.absolute_url(cover["content"])

        tags: List[str] = []
        for selector in (".book-genres a", ".post-tags a"):
            for a in soup.select(selector):
                text = a.text
                if text and text not in tags:
                    tags.append(text)
        novel.tags = tags
        novel.genres = list(tags)

    # -- volumes ------------------------------------------------------- #

    def _chunk_pages(self, download_url: str) -> List[Tuple[str, str]]:
        soup = self.scraper.get_soup(download_url)
        chunks: List[Tuple[str, str]] = []
        seen = set()
        for a in soup.select("a[href]"):
            url = self.absolute_url(a["href"])
            if not _CHUNK_RE.search(url) or url in seen:
                continue
            seen.add(url)
            label = re.sub(r"\s+", " ", a.text).strip()
            chunks.append((label, url))
        return chunks

    def _resolve_epub(self, chunk_url: str) -> Optional[str]:
        try:
            soup = self.scraper.get_soup(chunk_url)
        except Exception as e:
            logger.debug(f"Failed to open {chunk_url}: {e}")
            return None
        fallback: Optional[str] = None
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "")
            if any(host in href for host in _DRIVE_HOSTS):
                return href
            if fallback is None and (
                href.lower().endswith(".epub") or any(host in href for host in _FILE_HOSTS)
            ):
                fallback = href
        return fallback

    @staticmethod
    def _volume_title(label: str, volume_id: int) -> str:
        label = re.sub(r"\s+", " ", label or "").strip()
        label = re.sub(r"\s*\bepub\b.*$", "", label, flags=re.IGNORECASE).strip(" -–")
        match = _VOLUME_RE.search(label)
        if match:
            return f"Volume {int(match.group(1))}"
        if not label:
            return f"Volume {volume_id}"
        return label[:1].upper() + label[1:]

    # -- Crawler API --------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        self._init_state()
        soup = self.scraper.get_soup(self.absolute_url(novel.url))
        self._parse_meta(soup, novel)

        chunks = self._chunk_pages(novel.url.rstrip("/") + "/download/")
        if not chunks:
            raise LNException("No EPUB downloads found on this novel page")

        volumes: List[Tuple[str, str]] = []
        for label, chunk_url in chunks:
            if re.search(r"\bpdf\b", label, re.IGNORECASE):
                continue
            epub_url = self._resolve_epub(chunk_url)
            if epub_url:
                volumes.append((label or chunk_url, epub_url))
        if not volumes:
            raise LNException("No downloadable EPUB found on this novel page")

        next_id = 1
        for index, (label, url) in enumerate(volumes, start=1):
            book_key = (
                "v" + hashlib.md5(url.encode("utf-8"), usedforsecurity=False).hexdigest()[:10]
            )
            self._volume_urls_by_key[book_key] = url
            book = self._ensure_book(book_key, url)
            if book is None:
                logger.warning(f"Skipping unreadable EPUB volume: {label}")
                continue
            self.apply_book_metadata(novel, book)
            cover_url = self.book_cover_url(book)
            chapters, next_id = self.build_book_chapters(book, volume_id=index, start_id=next_id)
            novel.chapters.extend(chapters)
            novel.volumes.append(
                Volume(
                    id=index,
                    title=self._volume_title(label, index),
                    cover_url=cover_url,
                )
            )

        if not novel.title:
            slug = novel.url.rstrip("/").rsplit("/", 1)[-1]
            novel.title = slug.replace("-", " ").title()
