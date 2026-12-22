import logging
import re
from typing import Dict, List, Optional, Set
from urllib.parse import quote_plus

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)
# Per-chapter navigation blocks ("Lanjut ke -> ...", "Baca Semua Volume -> ...").
nav_regex = re.compile(r"^(Kembali|Lanjut)\s+ke\s*(:|->)|^Baca\s+Semua\s+Volume\s*->")


class ZhiEnd(CrawlerTemplate):
    base_url = [
        "http://zhi-end.blogspot.com/",
        "http://zhi-end.blogspot.co.id/",
    ]
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def search(self, query: str) -> List[SearchResult]:
        soup = self.scraper.get_soup(f"{self._home()}search?q={quote_plus(query)}&max-results=20")
        # Blogger has no novel-level search; drop chapter/volume posts, song
        # lyrics and reviews, and keep the remaining novel index posts.
        skip_markers = re.compile(
            r"(?i)chapter|volume|\bvol\b|\bbab\b|\barc\b|\bpart\b|catatan|prolog|epilog"
            r"|lirik|review|anime|ost|opening|ending|soundtrack"
        )
        results: List[SearchResult] = []
        for a in soup.select("h3.post-title a[href], h2.post-title a[href]"):
            title = a.text.strip()
            if not title or skip_markers.search(title):
                continue
            results.append(SearchResult(title=title, url=self.absolute_url(a["href"])))
        return results[:10]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        possible_title = require(soup.select_one("h1.entry-title"), "novel title", novel.url)
        novel.title = possible_title.text.strip()
        logger.info("Novel title: %s", novel.title)

        possible_image = soup.select_one("div.entry-content div a img")
        if possible_image:
            novel.cover_url = self.absolute_url(possible_image["src"])
        logger.info("Novel cover: %s", novel.cover_url)

        # "Story by : <author>" in the index post; the blog itself is the translator.
        root = soup.tag
        story_by = root.find(string=re.compile(r"Story by\s*:")) if root else None
        if story_by:
            match = re.search(r"Story by\s*:\s*(.+)", str(story_by))
            name = match.group(1).strip() if match else ""
            if not name:
                # Name sits in the next text node: "Story by :" <b>X</b>
                following = story_by.find_next(string=True)
                name = str(following).strip() if following else ""
            if name:
                novel.author = name
        novel.translators = ["Zhi End"]
        logger.info("Novel author: %s", novel.author)

        # Index post: "~> Volume N" headings (bold) followed by chapter links.
        # Walk both in document order; links before any heading stay volume-less.
        volume_ids: Dict[int, int] = {}
        current_volume: Optional[int] = None
        seen: Set[str] = set()
        for node in soup.select(
            'div.entry-content b, div.entry-content [href*="zhi-end.blogspot"]'
        ):
            if node.name == "b":
                heading = re.match(
                    r"^Volume\s+(\d+)\b", node.get_text(" ", strip=True), re.IGNORECASE
                )
                if heading:
                    number = int(heading.group(1))
                    if number not in volume_ids:
                        volume_id = len(volume_ids) + 1
                        volume_ids[number] = volume_id
                        novel.add_volume(id=volume_id, title=f"Volume {number}")
                    current_volume = volume_ids[number]
                continue

            # Chapter entries (links to sibling posts).
            url = self.absolute_url(node["href"], page_url=novel.url)
            title = node.text.strip()
            if not url or url in seen:
                continue
            if not title:
                continue
            seen.add(url)
            novel.add_chapter(url=url, title=title, volume=current_volume)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))

        body_parts = soup.select_one("div.post-body")
        if not body_parts:
            chapter.body = ""
            return
        # Drop navigation-only blocks before cleaning: the cleaner merges them
        # into the preceding paragraph, where a text filter cannot match.
        for node in body_parts.find_all(["div", "p"]):
            text = node.get_text(" ", strip=True)
            if len(text) < 250 and nav_regex.match(text):
                node.extract()

        chapter.body = self.cleaner.extract_contents(body_parts)
