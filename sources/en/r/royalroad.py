# -*- coding: utf-8 -*-
import logging
import re
from typing import Iterable, List, Optional
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_STATUSES = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "hiatus": "Hiatus",
    "inactive": "Hiatus",
    "dropped": "Hiatus",
    "stub": "Unknown",
}
_HIDDEN_RULE = re.compile(r"([^{}]+)\{[^{}]*display\s*:\s*none[^{}]*\}")
_CLASS_SELECTOR = re.compile(r"\.([A-Za-z0-9_-]+)")
_CHAPTERS_RE = re.compile(r"([\d,]+)\s+Chapters", re.IGNORECASE)
_SEPARATOR_RE = re.compile(r"^\*{3,}$")


class RoyalRoadCrawler(SoupTemplate):
    base_url = "https://www.royalroad.com/"
    can_search = True
    request_rate_limit = 1

    novel_title_selector = ".fic-header h1"
    novel_author_selector = '.fic-header a[href^="/profile/"]'
    novel_tags_selector = ".fiction-info .tags a.fiction-tag"

    def _find_status(self, root: PageSoup) -> Optional[str]:
        for label in root.select("span.label"):
            key = label.text.strip().lower()
            if key in _STATUSES:
                return _STATUSES[key]
        return None

    def _parse_listing(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        for item in soup.select(".fiction-list-item"):
            a = item.select_one(".fiction-title a[href]") or item.select_one("h2 a[href]")
            if not a:
                continue
            info_parts: List[str] = []
            stats = item.select_one(".stats")
            if stats:
                m = _CHAPTERS_RE.search(stats.get_text(" ", strip=True))
                if m:
                    info_parts.append(f"{m.group(1)} chapters")
            status = self._find_status(item)
            if status:
                info_parts.append(status)
            img = item.select_one("img[data-type='cover']")
            has_cover = bool(img) and "nocover" not in str(img.get("src") or "")
            results.append(
                SearchResult(
                    title=a.text.strip(),
                    url=self.absolute_url(str(a.get("href") or "")),
                    info=" | ".join(info_parts),
                    cover=image_url(self, img) if has_cover else None,
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(
            f"{self.base_url[0]}fictions/search?keyword={quote_plus(query)}"
        )
        return self._parse_listing(soup)

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one("meta[property='og:image']")
        if cover and cover.get("content"):
            novel.cover_url = self.absolute_url(str(cover.get("content")))
            return
        img = soup.select_one(".fic-header img.thumbnail[src]")
        if img and "nocover" not in str(img.get("src") or ""):
            novel.cover_url = self.absolute_url(str(img.get("src") or ""))

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        synopsis = soup.select_one(".fiction-info .description .hidden-content")
        if not synopsis:
            return
        for sep in synopsis.find_all("p", recursive=False):
            if _SEPARATOR_RE.match(sep.text.strip()):
                if sep.tag is not None:
                    for node in list(sep.tag.next_siblings):
                        node.extract()
                sep.decompose()
                break
        novel.synopsis = self.cleaner.extract_contents(synopsis)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        novel.edition = "Web Novel"
        status = self._find_status(soup)
        if status:
            novel.status = status

        warning = soup.find("strong", string=re.compile(r"^\s*Warning\s*$"))
        if warning:
            parent = warning.parent
            warnings = [li.text.strip() for li in parent.select("ul li")] if parent else []
            if any("ai-assisted" in w.lower() for w in warnings):
                novel.is_mtl = True
                logger.info("'%s' declares AI-assisted content; is_mtl set", novel.title)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        novel.volumes = [Volume(id=1, title="Volume 1")]
        seen = set()
        for row in soup.select("#chapters tr.chapter-row"):
            link = row.select_one("td a[href]")
            href = str(row.get("data-url") or (link.get("href") if link else "") or "")
            if not href or href in seen:
                continue
            seen.add(href)
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=self.absolute_url(href),
                    title=link.text.strip() if link else "",
                    volume=1,
                )
            )
        logger.info("Found %d chapters", len(novel.chapters))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))

        hidden_classes = set()
        for style in soup.find_all("style"):
            for selectors in _HIDDEN_RULE.findall(style.get_text()):
                hidden_classes.update(_CLASS_SELECTOR.findall(selectors))

        contents = soup.select_one(".chapter .chapter-content")
        if not contents:
            logger.warning("No chapter content for %s", chapter.url)
            chapter.body = ""
            return

        if hidden_classes:
            selector = ",".join(f".{c}" for c in sorted(hidden_classes))
            for el in contents.select(selector):
                el.decompose()
            logger.debug("Removed hidden watermark elements (%d classes)", len(hidden_classes))

        for note in contents.select(".author-note-portlet"):
            note.decompose()

        self.cleaner.clean_contents(contents)
        chapter.body = str(contents)
