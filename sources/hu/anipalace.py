"""AniPalace - Heaven Official's Blessing Hungarian fan translation."""

import io
import logging
import re
import threading
from typing import Dict, List
from urllib.parse import urlparse
import zipfile

from lncrawl.core import Chapter, CrawlerTemplate, Novel, PageSoup

logger = logging.getLogger(__name__)

NOVEL_HOME = "https://tgcf.anipalace.hu/"
_CHAPTER_RE = re.compile(r"/chapters/([^/]+)/")
_ANCHOR_RE = re.compile(r"window\.chapters\[(\d+)\]\s*=\s*'([^']+)'")
_NUMBER_RE = re.compile(r"#chapter(\d+)")


class AniPalaceCrawler(CrawlerTemplate):
    base_url = [
        "https://tgcf.anipalace.hu/",
        "https://anipalace.hu/",
    ]
    language = "hu"
    has_manga = False
    has_mtl = False

    def initialize(self) -> None:
        self._lock = threading.Lock()
        self._epubs: Dict[str, bytes] = {}
        self._anchors: Dict[str, Dict[int, str]] = {}

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        soup = self.scraper.get_soup(NOVEL_HOME)

        heading = soup.select_one("h1.title")
        novel.title = heading.get_text(" ", strip=True) if heading else ""

        info = self._home_info(soup)
        novel.author = info.get("Szerző", "")
        if info.get("Fordító"):
            novel.translators = [info["Fordító"]]
        if info.get("Lektor"):
            novel.editors = [info["Lektor"]]
        if info.get("Cím"):
            novel.alternative_titles = [x.strip() for x in info["Cím"].split(" / ") if x.strip()]

        paragraphs = [
            re.sub(r"^Összefoglaló\s*:\s*", "", p.get_text(" ", strip=True))
            for p in soup.select(".markdown-content p")
            if "".join(em.get_text(strip=True) for em in p.find_all("em")) != p.get_text(strip=True)
        ]
        novel.synopsis = "\n".join(p for p in paragraphs if p)

        cover = soup.select_one('meta[property="og:image"]')
        if cover and cover.get("content"):
            novel.cover_url = str(cover["content"])
        else:
            cover = soup.select_one(".card-image img.cover, .carousel img.cover")
            if cover and cover.get("src"):
                novel.cover_url = self.absolute_url(cover["src"])
        novel.status = "Completed"

        volume = novel.add_volume(title="Volume 1")
        self._read_chapters(novel, volume.id)

    def _home_info(self, soup: PageSoup) -> Dict[str, str]:
        info: Dict[str, str] = {}
        for li in soup.select(".markdown-content li"):
            strong = li.find("strong")
            if not strong:
                continue
            label = strong.get_text(strip=True).rstrip(": ").strip()
            full = li.get_text(" ", strip=True)
            value = full[len(strong.get_text(strip=True)) :].lstrip(": ").strip()
            if label:
                info[label] = value
        return info

    def _read_chapters(self, novel: Novel, volume_id: int) -> None:
        toc = self.scraper.get_soup(NOVEL_HOME + "toc/")
        for anchor in toc.select("ol li a[href]"):
            href = anchor.get("href")
            match = _NUMBER_RE.search(href)
            group_match = _CHAPTER_RE.search(str(urlparse(href).path))
            if not match or not group_match:
                continue
            number = int(match.group(1))
            title = anchor.get_text(" ", strip=True) or f"Chapter {number}"
            novel.add_chapter(
                id=number,
                title=title,
                url=self.absolute_url(href),
                volume=volume_id,
                group=group_match.group(1),
                number=number,
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        group = chapter.get("group") or self._group_of(chapter.url)
        number = chapter.get("number") or self._number_of(chapter.url)
        anchor = self._anchors_for(group).get(int(number or 0))
        if not anchor:
            logger.warning("No EPUB anchor for %s chapter %s", group, number)
            chapter.body = ""
            return

        data = self._epub_for(group)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            name = next(n for n in archive.namelist() if n.endswith(".xhtml") and "nav" not in n)
            soup = self.scraper.make_soup(archive.read(name).decode("utf-8", "ignore"))

        heading = soup.find(id=anchor)
        if not heading or not heading.tag or not soup.body:
            chapter.body = ""
            return

        parts: List[str] = []
        collecting = False
        heading_tag = heading.tag
        for element in soup.body.find_all(recursive=False):
            if element.tag is heading_tag:
                collecting = True
                continue
            if not collecting:
                continue
            if element.name == "h1":
                break
            parts.append(str(element))

        if not parts:
            chapter.body = ""
            return
        body = self.scraper.make_soup("".join(parts)).body
        chapter.body = self.cleaner.extract_contents(body) if body else ""

    @staticmethod
    def _group_of(url: str) -> str:
        match = _CHAPTER_RE.search(urlparse(url).path)
        return match.group(1) if match else ""

    @staticmethod
    def _number_of(url: str) -> int:
        match = _NUMBER_RE.search(url or "")
        return int(match.group(1)) if match else 0

    def _anchors_for(self, group: str) -> Dict[int, str]:
        with self._lock:
            found = self._anchors.get(group)
        if found is not None:
            return found
        soup = self.scraper.get_soup(f"{NOVEL_HOME}chapters/{group}/")
        found = {int(number): anchor for number, anchor in _ANCHOR_RE.findall(str(soup))}
        with self._lock:
            self._anchors[group] = found
        return found

    def _epub_for(self, group: str) -> bytes:
        with self._lock:
            found = self._epubs.get(group)
        if found is not None:
            return found
        response = self.scraper.get(f"{NOVEL_HOME}epubs/{group}.epub")
        data = bytes(response.content)
        with self._lock:
            self._epubs[group] = data
        return data
