"""Draconictls (draconictls.com): English light novel translations, custom site (no API).

- Discovery: the home page links every chapter as ``/<slug>/chapter/<n>``. A slug is either a
  standalone novel or one volume of a series. A series page ``/<slug>`` with an "Available
  Volumes" section groups its volume slugs.
- Series page metadata: the "Series Information" label/value lines, the "Complete English
  Translation by" line, the edition from the lead line, and the "Story Synopsis" paragraphs.
- Titles: the series page <h1>, else a chapter page <title>.
- Volumes: one Volume per volume slug, in number order; covers from the volume cards.
- Body: ``.chapter-content``; the Mimicard ``<aside>`` study ads are removed.
"""

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)
_CHAPTER_HREF = re.compile(r"^/([a-z0-9_-]+)/chapter/(\d+)/?$")
_SERIES_HREF = re.compile(r"^/([a-z0-9_-]+)/?$")
_VOLUME_SUFFIX = re.compile(r"-v(\d+)(?:_(\d+))?$")
_TITLE_TAIL = re.compile(r"\s+-\s+(Chapter|Volume)\s.*$")
_TRANSLATION = re.compile(r"Complete English Translation by\s+(.+)", re.IGNORECASE)
_EDITION = re.compile(r"\b(light|web) novel series\b", re.IGNORECASE)
_LABEL_LINE = re.compile(r"^([A-Za-z][A-Za-z ]{1,30}):\s*(.+)$")
_SYNOPSIS_HEAD = re.compile(r"synopsis|about this novel", re.IGNORECASE)
_FIELD = {
    "author": "author",
    "publisher": "publisher",
    "genre": "tags",
    "theme": "tags",
    "status": "status",
    "translator": "translator",
    "original title": "alt",
}


class DraconicTlsCrawler(SoupTemplate):
    base_url = ["https://draconictls.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._groups: Optional[List[Dict[str, Any]]] = None

    def _build_groups(self) -> List[Dict[str, Any]]:
        if self._groups is not None:
            return self._groups
        origin = self.scraper.origin
        soup = self.scraper.get_soup(origin)
        chapters: Dict[str, Dict[int, str]] = {}
        for a in soup.select("a[href]"):
            m = _CHAPTER_HREF.match(str(a.get("href") or "").split("#")[0])
            if m:
                label = a.text or f"Chapter {m.group(2)}"
                chapters.setdefault(m.group(1), {}).setdefault(int(m.group(2)), label)

        series: Dict[str, Dict[str, Any]] = {}
        for a in soup.select("a[href]"):
            m = _SERIES_HREF.match(str(a.get("href") or "").split("#")[0])
            if not m or m.group(1) in chapters or m.group(1) in series:
                continue
            try:
                page = self.scraper.get_soup(origin + m.group(1))
            except Exception as e:
                logger.warning("series page %s failed: %s", m.group(1), e)
                continue
            vols = self._available_volumes(page)
            if vols:
                series[m.group(1)] = {"soup": page, "vols": vols}

        groups: List[Dict[str, Any]] = []
        claimed = set()
        for slug, info in series.items():
            slugs = [s for s in info["vols"] if s in chapters]
            if not slugs:
                continue
            claimed.update(slugs)
            groups.append(
                {
                    "slug": slug,
                    "slugs": slugs,
                    "soup": info["soup"],
                    "covers": info["vols"],
                }
            )

        by_base: Dict[str, List[str]] = {}
        for slug in chapters:
            if slug not in claimed:
                by_base.setdefault(_VOLUME_SUFFIX.sub("", slug), []).append(slug)
        for base, slugs in by_base.items():
            groups.append(
                {
                    "slug": base if base in slugs else slugs[0],
                    "slugs": slugs,
                    "soup": None,
                    "covers": {},
                }
            )

        order = {slug: i for i, slug in enumerate(chapters)}
        groups.sort(key=lambda g: min(order[s] for s in g["slugs"]))
        for g in groups:
            g["url"] = origin + g["slug"]
            g["chapters"] = {s: chapters[s] for s in g["slugs"]}
            g["title"] = self._group_title(g, chapters)
        self._groups = groups
        return groups

    def _available_volumes(self, page: PageSoup) -> Dict[str, str]:
        heading = next(
            (
                h
                for h in page.find_all(["h2", "h3"])
                if "available volumes" in h.get_text(separator=" ", strip=True).lower()
            ),
            None,
        )
        if not heading:
            return {}
        section = heading.parent or heading
        out: Dict[str, str] = {}
        for a in section.select("a[href]"):
            m = _SERIES_HREF.match(str(a.get("href") or "").split("#")[0])
            if m and m.group(1) not in out:
                out[m.group(1)] = ""
        for img in section.select("img"):
            node = img
            for _ in range(4):
                node = node.parent
                if not node:
                    break
                link_tag = node.find("a", href=True)
                if link_tag and _SERIES_HREF.match(str(link_tag.get("href") or "").split("#")[0]):
                    m = _SERIES_HREF.match(str(link_tag.get("href") or "").split("#")[0])
                    slug = m.group(1) if m else ""
                    if slug in out and not out[slug]:
                        out[slug] = image_url(self, img)
                    break
        return out

    def _group_title(self, g: Dict[str, Any], chapters: Dict[str, Dict[int, str]]) -> str:
        if g["soup"] is not None:
            h1 = g["soup"].select_one("h1")
            if h1:
                return h1.text
        title = ""
        slug = g["slugs"][0]
        for num in sorted(chapters[slug])[:3]:
            try:
                soup = self.scraper.get_soup(f"{self.scraper.origin}{slug}/chapter/{num}")
            except Exception as e:
                logger.debug("draconictls chapter %s page failed: %s", num, e)
                continue
            raw = soup.select_one("title")
            text = raw.text.split(" | ")[0] if raw else ""
            title = _TITLE_TAIL.sub("", text).strip()
            if title:
                break
        return title

    def _group_for(self, url: str) -> Optional[Dict[str, Any]]:
        url = url.rstrip("/")
        slug = url.split("/")[-1]
        for g in self._build_groups():
            if g["url"].rstrip("/") == url or slug in g["slugs"]:
                return g
        return None

    def search(self, query: str) -> Iterable[SearchResult]:
        q = query.lower()
        return [
            SearchResult(title=g["title"], url=g["url"])
            for g in self._build_groups()
            if g["title"] and q in g["title"].lower()
        ][:50]

    def read_novel(self, novel: Novel) -> None:
        group = self._group_for(novel.url)
        if group is None:
            raise LNException(f"Unknown Draconictls series: {novel.url}")
        novel.title = group["title"]
        novel.translators = []
        soup = group["soup"] or self.scraper.get_soup(group["url"])
        h1 = soup.select_one("h1")
        if h1 and h1.text == novel.title:
            self._apply_series_page(soup, novel)

        volumes: List[Tuple[float, str]] = []
        for slug in group["slugs"]:
            m = _VOLUME_SUFFIX.search(slug)
            num = (int(m.group(1)) + (int(m.group(2)) / 10 if m.group(2) else 0)) if m else 1
            volumes.append((num, slug))
        volumes.sort()
        standalone = len(volumes) == 1 and not _VOLUME_SUFFIX.search(volumes[0][1])

        for vid, (num, slug) in enumerate(volumes, start=1):
            cover = group["covers"].get(slug) or ""
            if standalone:
                novel.volumes.append(Volume(id=vid))
            else:
                label = f"{num:g}"
                novel.volumes.append(Volume(id=vid, title=f"Volume {label}", cover_url=cover))
            for n, label in sorted(group["chapters"][slug].items()):
                novel.chapters.append(
                    Chapter(
                        id=len(novel.chapters) + 1,
                        title=label,
                        url=f"{self.scraper.origin}{slug}/chapter/{n}",
                        volume=vid,
                    )
                )
        if not novel.cover_url:
            covers = [c for c in (group["covers"].get(s) for _, s in volumes) if c]
            novel.cover_url = covers[0] if covers else ""

    def _apply_series_page(self, soup: PageSoup, novel: Novel) -> None:
        for p in soup.select("p"):
            text = p.get_text(separator=" ", strip=True)
            m = _TRANSLATION.search(text)
            if m and m.group(1) not in novel.translators:
                novel.translators.append(m.group(1).strip())
            m = _EDITION.search(text)
            if m and not novel.edition:
                novel.edition = f"{m.group(1).title()} Novel"
            m = _LABEL_LINE.match(text)
            if not m:
                continue
            field = _FIELD.get(m.group(1).strip().lower())
            value = m.group(2).strip()
            if field == "author":
                novel.author = value
            elif field == "publisher":
                novel.original_publisher = value
            elif field == "translator" and value not in novel.translators:
                novel.translators.append(value)
            elif field == "tags":
                novel.tags += [t.strip() for t in value.split(",") if t.strip()]
            elif field == "alt":
                novel.alternative_titles.append(value)
            elif field == "status":
                novel.status = _parse_status(value)
        novel.tags = list(dict.fromkeys(novel.tags))
        novel.synopsis = _synopsis(soup)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        box = soup.select_one(".chapter-content")
        if not box:
            raise LNException(f"Chapter body not found: {chapter.url}")
        for ad in box.select("aside"):
            ad.decompose()
        chapter.body = self.cleaner.extract_contents(box)


def _synopsis(soup: PageSoup) -> str:
    for h in soup.find_all(["h2", "h3", "h4"]):
        if not _SYNOPSIS_HEAD.search(h.get_text(separator=" ", strip=True)):
            continue
        paras: List[str] = []
        if not h.tag:
            continue
        for el in h.tag.find_all_next(["p", "h2", "h3", "h4"]):
            if el.name != "p":
                if paras or not _SYNOPSIS_HEAD.search(el.get_text(separator=" ", strip=True)):
                    break
                continue
            t = el.get_text(separator=" ", strip=True)
            if t:
                paras.append(t)
        if paras:
            return "\n".join(paras)
    return ""


def _parse_status(value: str) -> str:
    text = value.lower()
    m = re.search(r"([^,()]+)\(translation\)", text)
    if m:
        text = m.group(1)
    if "ongoing" in text:
        return "Ongoing"
    if "complete" in text:
        return "Completed"
    if "hiatus" in text:
        return "Hiatus"
    return "Unknown"
