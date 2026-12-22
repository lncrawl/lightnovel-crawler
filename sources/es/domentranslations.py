import logging
import re
import time
from typing import Dict, Iterable, Tuple
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import drop_matching, image_url

logger = logging.getLogger(__name__)

_VOLUME_RE = re.compile(r"^\s*Volume\s+(\d+)", re.IGNORECASE)
_SKIP_TITLE_RE = re.compile(r"^\s*illustrations?\s*$", re.IGNORECASE)
_BOILERPLATE_RE = re.compile(r"^\s*(join the discord|if you like our work)", re.IGNORECASE)
_PROJECT_CACHE_TTL = 3600.0
_project_cache: Dict[str, Tuple[float, Dict[str, Tuple[str, str]]]] = {}
_LISTS = (
    ("ongoing-projects/", NovelStatus.ongoing.value),
    ("completed-projects/", NovelStatus.completed.value),
)


class CclawTranslations(Crawler):
    base_url = [
        "https://cclawtranslations.home.blog/",
        "https://domentranslations.wordpress.com/",
    ]
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _is_cclaw(self) -> bool:
        return "cclawtranslations" in self.scraper.origin

    def _project_lists(self) -> Dict[str, Tuple[str, str]]:
        """Map each project TOC URL to (status, title), read from the project pages."""
        home = self._home()
        hit = _project_cache.get(home)
        if hit and time.monotonic() - hit[0] < _PROJECT_CACHE_TTL:
            return hit[1]

        found: Dict[str, Tuple[str, str]] = {}
        for path, status in _LISTS:
            soup = self.scraper.get_soup(f"{home}{path}")
            for a in soup.select("a[href]"):
                href = str(a.get("href") or "").split("?")[0]
                if href.endswith("-toc/") and href.startswith(home):
                    text = a.get_text(" ", strip=True)
                    # An image link has no text; keep the first titled link instead.
                    if text and href not in found:
                        found[href] = (status, text)
        if not found:
            raise LNException("No projects found on the project pages")
        _project_cache[home] = (time.monotonic(), found)
        return found

    def search(self, query: str) -> Iterable[SearchResult]:
        if not self._is_cclaw():
            return []
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        results = [
            SearchResult(title=title, url=toc_url, info=status)
            for toc_url, (status, title) in self._project_lists().items()
        ]
        return [r for r in results if all(t in r.title.lower() for t in terms)][:50]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        if not self._is_cclaw():
            self._read_domentranslations(soup, novel)
            return

        novel.language = "en"
        status_by_url = self._project_lists()
        status, _ = status_by_url.get(novel.url.split("?")[0], (NovelStatus.unknown.value, ""))
        novel.status = status

        title_el = soup.select_one("h1.entry-title, h1")
        raw = title_el.get_text(" ", strip=True) if title_el else ""
        novel.title = re.sub(r"\s+ToC\s*$", "", raw, flags=re.IGNORECASE).strip()
        if not novel.title:
            raise LNException(f"No title on {novel.url}")

        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            novel.cover_url = self.absolute_url(str(og.get("content") or ""))

        content = soup.select_one(".entry-content")
        if not content:
            raise LNException(f"No table of contents on {novel.url}")

        volume_id = 0
        volume_titles: Dict[int, str] = {}
        covers: Dict[int, str] = {}
        seen = set()
        for el in content.find_all(True):
            if el.name in ("h2", "h3"):
                m = _VOLUME_RE.match(el.get_text(" ", strip=True))
                if m:
                    volume_id = int(m.group(1))
                    volume_titles[volume_id] = f"Volume {volume_id}"
                continue
            if el.name == "img" and volume_id and volume_id not in covers:
                src = image_url(self, el)
                if src:
                    covers[volume_id] = src
                continue
            if el.name != "a" or not el.get("href"):
                continue
            href = str(el.get("href")).split("?")[0]
            text = el.get_text(" ", strip=True)
            if "cclawtranslations.home.blog/20" not in href or _SKIP_TITLE_RE.match(text):
                continue
            if href in seen or not text:
                continue
            seen.add(href)
            vol = volume_id or 1
            novel.add_chapter(url=href, title=text, volume=vol)

        used = sorted({c.volume for c in novel.chapters if c.volume is not None})
        for v in used:
            cover = covers.get(v)
            if cover:
                novel.add_volume(
                    id=v,
                    title=volume_titles.get(v, f"Volume {v}"),
                    cover_url=cover,
                )
            else:
                novel.add_volume(id=v, title=volume_titles.get(v, f"Volume {v}"))
        if not novel.chapters:
            logger.warning("No chapters found for %s", novel.url)

    def _read_domentranslations(self, soup: PageSoup, novel: Novel) -> None:
        novel.language = "es"
        title = soup.select_one('meta[property="og:title"]')
        novel.title = str(title.get("content") or "") if title else ""

        cover = soup.select_one('meta[property="og:image"]')
        if cover:
            novel.cover_url = self.absolute_url(str(cover.get("content") or ""))

        author = soup.select_one('meta[property="og:site_name"]')
        if author:
            novel.author = str(author.get("content") or "")

        toc_parts = soup.select_one("div.entry-content")
        if not toc_parts:
            return
        for notoc in toc_parts.select(
            ".sharedaddy, .inline-ad-slot, .code-block, script, hr, .adsbygoogle"
        ):
            notoc.extract()

        hostname = urlparse(novel.url).hostname or ""
        seen = set()
        for a in toc_parts.select("a[href]"):
            href = str(a.get("href") or "")
            if not re.search(hostname + r"/\d{4}/\d{2}/", href):
                continue
            url = self.absolute_url(href)
            if url in seen:
                continue
            seen.add(url)
            novel.add_chapter(title=a.get_text(strip=True), url=url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        body = soup.select_one("div.entry-content")
        if not body:
            chapter.body = ""
            return

        if self._is_cclaw():
            if soup.select_one("form.post-password-form"):
                raise LNException(f"Password-protected chapter: {chapter.url}")
            for bad in body.select(
                "script, style, ins, iframe, form, .sharedaddy, .jp-relatedposts, .wpcom-remote-login"
            ):
                bad.extract()
            for p in body.find_all("p"):
                if _BOILERPLATE_RE.match(p.get_text(" ", strip=True)):
                    p.extract()
            chapter.body = self.cleaner.extract_contents(body)
            return

        body_html = self.cleaner.extract_contents(body)
        chapter.body = drop_matching(body_html, r"CONTENIDO\s*\|\s*SIGUIENTE")

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
