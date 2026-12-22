"""novelbun.com: English web-novel site, one translator credited on each novel.

Route: HTML. ``/novels/`` is a single page listing every novel; its entries read
"(Completed) Title" or "(Ongoing) Title". A novel page (``/novels/<slug>/``) gives the
author, translator, status and blurb, and links the full chapter list at
``/novels/<slug>/chapters/`` (newest first, not paged). A chapter is
``/novels/<slug>/chapters/<chapter>/``. Its body is the element with the most direct
``<p>`` children, minus the support popup. A chapter-list entry reads
"Chapter N: <title> -> <upload date>" (or "vN cN: <title>" for volume N, chapter N); the
date is not part of the title.
"""

import logging
import re
from typing import Dict, List, Optional
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url, tag_text

logger = logging.getLogger(__name__)

# "(Completed) Title" on the /novels/ list.
_STATUS_PREFIX = re.compile(r"^\(\s*(completed|ongoing|hiatus|dropped)\s*\)\s*", re.IGNORECASE)
# Detail labels on a novel page (each followed by its value on the next line).
_DETAIL_LABELS = {"author", "translator", "status"}
_STATUS = {
    "completed": NovelStatus.completed.value,
    "ongoing": NovelStatus.ongoing.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.cancelled.value,
}
# Genre or tag words that mark adult content.
_ADULT = re.compile(r"\b(smut|nsfw|erotic\w*|adult|18\+|explicit|mature)\b", re.IGNORECASE)
_LOCKED = re.compile(
    r"\b(this chapter is locked|unlock (?:this|the) chapter|members? only)\b",
    re.IGNORECASE,
)
# Chapter label on the chapter list: "Chapter N:" or "vN cN:" (volume N, chapter N).
_CHAPTER_LABEL = re.compile(r"^(?:v(\d+)\s*c(\d+)|Chapter\s+(\d+))\s*:\s*", re.IGNORECASE)


class NovelbunCrawler(SoupTemplate):
    base_url = ["https://novelbun.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    novel_title_selector = "h1"

    def initialize(self) -> None:
        self._catalog_cache: Optional[List[SearchResult]] = None

    def _catalog(self) -> List[SearchResult]:
        if getattr(self, "_catalog_cache", None) is not None:
            return self._catalog_cache or []
        base = self.scraper.origin.rstrip("/")
        soup = self.scraper.get_soup(f"{base}/novels/")
        out: List[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            parts = [s for s in urlparse(str(a.get("href"))).path.split("/") if s]
            if len(parts) != 2 or parts[0] != "novels" or parts[1] in seen:
                continue
            text = tag_text(a)
            if not text:  # cover links carry no text
                continue
            seen.add(parts[1])
            match = _STATUS_PREFIX.match(text)
            status = match.group(1).capitalize() if match else ""
            title = _STATUS_PREFIX.sub("", text).strip()
            out.append(
                SearchResult(
                    title=title,
                    url=f"{base}/novels/{parts[1]}/",
                    info=status,
                )
            )
        self._catalog_cache = out
        return out

    def search(self, query: str) -> List[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    def _detail_fields(self, soup: PageSoup) -> Dict[str, str]:
        main = soup.select_one("main") or soup.body or soup
        lines = [
            line.strip() for line in main.get_text("\n", strip=True).split("\n") if line.strip()
        ]
        fields: Dict[str, str] = {}
        for i, line in enumerate(lines[:-1]):
            if not line.endswith(":"):
                continue
            key = line.rstrip(":").strip().lower()
            if key in _DETAIL_LABELS and key not in fields and len(lines[i + 1]) < 200:
                fields[key] = lines[i + 1].strip()
        return fields

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        fields = self._detail_fields(soup)
        novel.author = fields.get("author", "")
        if fields.get("translator"):
            novel.translators = [fields["translator"]]

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        fields = self._detail_fields(soup)
        novel.status = _STATUS.get(fields.get("status", "").lower(), NovelStatus.unknown.value)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        meta = soup.select_one("meta[name='description']")
        novel.synopsis = str(meta.get("content") or "").strip() if meta else ""

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        main = soup.select_one("main") or soup.body or soup
        img = next(
            (i for i in main.select("img") if "cover" in str(i.get("alt") or "").lower()),
            None,
        )
        if img is not None:
            cover = image_url(self, img)
            if cover:
                novel.cover_url = cover

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        main = soup.select_one("main") or soup.body or soup
        tags: List[str] = []
        for a in main.select("a[href^='/genres/'], a[href^='/tags/']"):
            text = tag_text(a)
            if text and text not in tags:
                tags.append(text)
        novel.tags = tags
        if _ADULT.search(" ".join(tags + [novel.synopsis])):
            novel.is_adult = True

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        url = self.absolute_url(novel.url)
        chapters_url = url.rstrip("/") + "/chapters/"
        base_path = urlparse(url).path.rstrip("/") + "/chapters"
        listing = self.scraper.get_soup(chapters_url)
        entries = []
        seen = set()
        origin = self.scraper.origin.rstrip("/")
        for a in listing.select("a[href]"):
            path = urlparse(str(a.get("href"))).path.rstrip("/")
            if not path.startswith(base_path + "/") or path in seen:
                continue
            seen.add(path)
            # "Chapter 158: Extra 2 -> Sep 14, 2024": label, then title, then the date.
            raw = tag_text(a).split("→")[0].strip()
            match = _CHAPTER_LABEL.match(raw)
            if match:
                vol = int(match.group(1)) if match.group(1) else None
                num = int(match.group(2) or match.group(3))
                label = raw[match.end() :].strip()
            else:
                vol, num, label = None, None, raw
            entries.append((vol, num, f"{origin}{path}/", label))

        # The list is sorted by upload date, and chapters sharing a date come out in no
        # fixed order. Reading order is (volume, chapter number) from each label.
        if entries and all(num is not None for _, num, _, _ in entries):
            top = max((e[0] for e in entries if e[0] is not None), default=0)
            entries.sort(key=lambda e: (e[0] if e[0] is not None else top, e[1]))
        else:
            entries.reverse()
        volume = novel.add_volume(id=1, title="Volume 1")
        for _, _, url, label in entries:
            novel.add_chapter(url=url, title=label, volume=volume.id)
        if not novel.chapters:
            raise LNException(f"No chapters for {novel.url}")

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        main = soup.select_one("main") or soup.body
        if not main:
            raise LNException(f"Missing chapter body at {chapter.url}")
        box = max(
            main.find_all("div"),
            key=lambda d: len(d.find_all("p", recursive=False)),
            default=None,
        )
        if box is None or not box.find_all("p", recursive=False):
            if _LOCKED.search(main.get_text(" ", strip=True)):
                raise LNException(f"Locked chapter: {chapter.url}")
            raise LNException(f"No chapter body at {chapter.url}")
        for junk in box.select("script, style, iframe, ins, button, form, .support-popup"):
            junk.decompose()
        # A leading paragraph that repeats the chapter title is dropped.
        want = " ".join((chapter.title or "").lower().split())
        first = next((p for p in box.find_all("p", recursive=False)[:2]), None)
        if want and first is not None:
            got = " ".join(first.get_text(" ", strip=True).lower().split())
            if got.startswith(want):
                first.decompose()
        chapter.body = self.cleaner.extract_contents(box)
