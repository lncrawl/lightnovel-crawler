"""armaell-library.net — static archive of compiled light-novel EPUBs/PDFs.

Each novel page lists one EPUB download per volume. ``/download/...`` is an ad
interstitial whose "click here" anchor points at the real file under
``/file/...``; that anchor is resolved once per volume and the EPUB is fed to
:class:`~lncrawl.templates.epub.EpubCrawler`, so metadata (title/author/cover/
synopsis) and chapters come straight out of the archive.

The site also exposes ``/api/novel/list`` (title + alternate titles + author for
every work). It is used for search and to fill in alternate titles, which the
HTML page does not show.
"""

import hashlib
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.epub import EpubCrawler

logger = logging.getLogger(__name__)

# Wuxiaworld-derived EPUBs put a "Previous Chapter Next Chapter" bar at the top
# and bottom of every chapter; the cleaned body turns it into a plain paragraph.
_NAV_PARAGRAPH_RE = re.compile(
    r"<p>\s*(?:Previous|Next) Chapter(?:\s+(?:Previous|Next) Chapter)?\s*</p>"
)


class ArmaellLibraryCrawler(EpubCrawler):
    base_url = [
        "https://armaell-library.net/",
        "https://www.armaell-library.net/",
    ]
    language = "en"
    can_search = True

    # -- catalog ------------------------------------------------------- #

    def _catalog(self) -> List[Dict[str, Any]]:
        origin = self.scraper.origin.rstrip("/")
        try:
            data = self.scraper.get_json(f"{origin}/api/novel/list")
        except Exception as e:
            logger.warning(f"armaell catalog fetch failed: {e}")
            return []
        return data if isinstance(data, list) else []

    @staticmethod
    def _catalog_terms(entry: Dict[str, Any]) -> str:
        terms = [entry.get("title") or "", entry.get("author") or ""]
        terms.extend(entry.get("titles") or [])
        return " ".join(str(t) for t in terms).lower()

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip().lower()
        results: List[SearchResult] = []
        for entry in self._catalog():
            if query and query not in self._catalog_terms(entry):
                continue
            url = entry.get("url")
            if not url:
                continue
            results.append(
                SearchResult(
                    title=(entry.get("title") or "").strip(),
                    url=urljoin(self.scraper.origin.rstrip("/") + "/", str(url)),
                    info=entry.get("author") or "",
                )
            )
            if len(results) >= 10:
                break
        return results

    # -- metadata ------------------------------------------------------ #

    def _apply_alternate_titles(self, novel: Novel) -> None:
        target = urlparse(novel.url).path.rstrip("/").lower()
        for entry in self._catalog():
            if urlparse(entry.get("url") or "").path.rstrip("/").lower() != target:
                continue
            titles = [
                str(t).strip()
                for t in entry.get("titles") or []
                if str(t).strip() and str(t).strip() != novel.title
            ]
            if titles:
                novel.alternative_titles = titles
            return

    def _parse_meta(self, soup: PageSoup, novel: Novel) -> None:
        meta = soup.select_one('meta[property="og:title"]')
        if meta and meta.get("content"):
            novel.title = str(meta["content"]).strip()

        cover = soup.select_one('meta[property="og:image"]')
        if cover and cover.get("content"):
            novel.cover_url = self.absolute_url(cover["content"])

        author = soup.select_one('meta[property="og:book:author"]')
        if not (author and author.get("content")):
            author = soup.select_one("#title small a")
        if author:
            name = str(author.get("content") or author.text)
            if name:
                novel.author = name.strip()

        translators: List[str] = []
        for a in soup.select("a[title='Translator']"):
            name = a.text
            if name and name not in translators:
                translators.append(name)
        if translators:
            novel.translators = translators

        publisher = soup.select_one("a[title='Publisher']")
        if publisher:
            name = publisher.text
            if name:
                novel.original_publisher = name

        desc = soup.select_one(".description")
        if desc:
            novel.synopsis = self.cleaner.extract_contents(desc)

        tags = [a.text for a in soup.select(".tags a") if a.text]
        novel.genres = tags
        novel.tags = list(tags)

    # -- volumes ------------------------------------------------------- #

    def _resolve_epub(self, download_url: str) -> Optional[str]:
        """Resolve a ``/download/...`` interstitial to the real ``/file/...`` URL."""
        try:
            soup = self.scraper.get_soup(download_url)
        except Exception as e:
            logger.debug(f"Failed to open {download_url}: {e}")
            return None
        link = soup.select_one("a[href*='/file/']")
        if link and link.get("href"):
            return self.absolute_url(link["href"])
        return None

    def _volume_urls(self, soup: PageSoup) -> List[Tuple[str, str]]:
        """(EPUB url, site volume name) per volume card, in page order."""
        volumes: List[Tuple[str, str]] = []
        seen = set()
        for card in soup.select(".bookpresentation"):
            link = card.select_one("a.download-link[href*='/download/book/epub/']")
            if not link or not link.get("href"):
                continue
            epub_url = self._resolve_epub(self.absolute_url(link["href"]))
            if epub_url and epub_url not in seen:
                seen.add(epub_url)
                name = card.select_one(".title")
                title = name.text if name else ""
                volumes.append((epub_url, title))
        if not volumes:
            for a in soup.select("a.download-link[href*='/download/book/epub/']"):
                epub_url = self._resolve_epub(self.absolute_url(a["href"]))
                if epub_url and epub_url not in seen:
                    seen.add(epub_url)
                    volumes.append((epub_url, ""))
        return volumes

    def _apply_publisher(self, novel: Novel, book: Any) -> None:
        """Lift ``dc:publisher`` out of the OPF (often the source publisher)."""
        if novel.original_publisher:
            return
        try:
            data = book.zip.read(book.opf_path)
        except Exception:
            return
        match = re.search(
            rb"<dc:publisher[^>]*>(.*?)</dc:publisher>", data, re.IGNORECASE | re.DOTALL
        )
        if not match:
            return
        value = re.sub(rb"\s+", b" ", match.group(1)).strip().decode("utf-8", "replace")
        if value:
            novel.original_publisher = value

    @staticmethod
    def _volume_title(url: str, index: int) -> str:
        # .../book/epub/<slug>/<volume-label>/<token> -> <volume-label>
        parts = [p for p in urlparse(url).path.split("/") if p]
        label = parts[-2] if len(parts) >= 2 else ""
        label = label.replace("-", " ").replace("_", " ").strip()
        return label.title() if label else f"Volume {index}"

    # -- Crawler API --------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.edition = "Light Novel"
        self._init_state()
        soup = self.scraper.get_soup(self.absolute_url(novel.url))
        self._parse_meta(soup, novel)
        self._apply_alternate_titles(novel)

        volumes = self._volume_urls(soup)
        if not volumes:
            raise LNException("No EPUB downloads found on this novel page")

        next_id = 1
        for index, (url, name) in enumerate(volumes, start=1):
            stable = url.rstrip("/").rsplit("/", 1)[0]
            book_key = (
                "v" + hashlib.md5(stable.encode("utf-8"), usedforsecurity=False).hexdigest()[:10]
            )
            self._volume_urls_by_key[book_key] = url
            book = self._ensure_book(book_key, url)
            if book is None:
                logger.warning(f"Skipping unreadable EPUB volume: {url}")
                continue
            self.apply_book_metadata(novel, book)
            self._apply_publisher(novel, book)
            cover_url = self.book_cover_url(book)
            chapters, next_id = self.build_book_chapters(book, volume_id=index, start_id=next_id)
            novel.chapters.extend(chapters)
            novel.volumes.append(
                Volume(
                    id=index,
                    title=name or self._volume_title(url, index),
                    cover_url=cover_url,
                )
            )

        if not novel.title:
            novel.title = novel.url.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")

    def download_chapter(self, chapter: Chapter) -> None:
        super().download_chapter(chapter)
        chapter.body = _NAV_PARAGRAPH_RE.sub("", chapter.body or "")
