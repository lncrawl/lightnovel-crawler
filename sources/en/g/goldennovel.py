"""Golden Novel (goldennovel.com) - English translations of Chinese web novels.

WordPress site with the custom "novelpress" theme (``np-`` class prefixes).

* Search: ``/?s=<query>`` -> ``.np-novel-card`` cards.
* Novel: ``/index.php/category/<genre>/<slug>/``. The novel's chapter list is
  read from the per-novel RSS feed (``.../<slug>/feed/``), which contains every
  chapter (newest first; reversed here).
* Chapter: ``div.np-chapter__content.np-reader-content``.
"""

import logging
import re
from typing import Iterable, List
from urllib.parse import quote_plus, urlparse
from xml.etree import ElementTree

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, parse_status
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_CATEGORY_RE = re.compile(r"^/index\.php/(?:category/)?([^/]+)/([^/]+)/?")


class GoldenNovelCrawler(SoupTemplate):
    base_url = "https://goldennovel.com/"
    language = "en"
    can_search = True

    def _novel_url_from(self, url: str) -> str:
        """Normalise any novel/chapter URL to the category-form novel URL."""
        path = urlparse(self.absolute_url(url)).path
        match = _CATEGORY_RE.match(path)
        if not match or match.group(1) in ("category", "page", "feed"):
            return self.absolute_url(url)
        genre, slug = match.group(1), match.group(2)
        return self.absolute_url(f"/index.php/category/{genre}/{slug}/")

    def _cards_to_results(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for card in soup.select(".np-novel-card"):
            a = card.select_one(".np-novel-card__title a[href]")
            if not a:
                continue
            href = str(a.get("href") or "")
            if "/index.php/category/" not in href or href in seen:
                continue
            seen.add(href)
            author = card.select_one(".np-novel-card__author")
            genre = card.select_one(".np-novel-card__genre")
            info_parts: List[str] = []
            if author:
                info_parts.append(author.get_text(separator=" ", strip=True))
            if genre:
                info_parts.append(genre.get_text(separator=" ", strip=True))
            results.append(
                SearchResult(
                    title=a.get_text(separator=" ", strip=True),
                    url=self.absolute_url(href),
                    info=" | ".join(info_parts) or "",
                    cover=image_url(self, card.select_one("img.np-cover-img")),
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}?s={quote_plus(query)}")
        return self._cards_to_results(soup)

    def read_novel(self, novel: Novel) -> None:
        novel.edition = "Web Novel"
        novel_url = self._novel_url_from(novel.url)
        novel.url = novel_url
        soup = self.scraper.get_soup(novel_url)

        title = soup.select_one("h1.np-novel__title")
        if title:
            novel.title = title.get_text(separator=" ", strip=True)

        cover = soup.select_one(".np-novel__cover img.np-cover-img")
        if cover and cover.get("src"):
            novel.cover_url = self.absolute_url(str(cover.get("src")))

        genres: List[str] = []
        for li in soup.select(".np-novel__facts li"):
            label = li.select_one(".np-fact-label")
            if not label:
                continue
            key = label.text.lower()
            label_text = label.get_text(separator=" ", strip=True)
            text = li.get_text(separator=" ", strip=True)
            value = text[len(label_text) :].strip() if text.startswith(label_text) else text
            links = [a.get_text(separator=" ", strip=True) for a in li.select("a")]
            if key == "author":
                novel.author = ", ".join(x for x in (links or [value]) if x)
            elif key == "genres":
                genres = links
            elif key == "status":
                novel.status = parse_status(value.lower()) or "Unknown"
        novel.tags = [g for g in genres if g]

        original_title = soup.select_one(".np-novel__original-title")
        if original_title and original_title.text:
            novel.alternative_titles = [original_title.text.strip("《》")]

        synopsis = soup.select_one("section.np-novel__synopsis .np-prose")
        if synopsis:
            for bad in synopsis.select(".np-novel__original"):
                bad.extract()
            novel.synopsis = synopsis.get_text(separator="\n", strip=True)

        feed_link = soup.select_one("a.np-btn--rss[href]")
        feed_url = (
            self.absolute_url(str(feed_link.get("href")))
            if feed_link
            else novel_url.rstrip("/") + "/feed/"
        )
        self._read_chapters_from_feed(feed_url, novel)

    def _read_chapters_from_feed(self, feed_url: str, novel: Novel) -> None:
        response = self.scraper.get(feed_url)
        root = ElementTree.fromstring(response.content)
        items = root.findall("./channel/item")
        for item in reversed(items):
            link = (item.findtext("link") or "").strip()
            if not link:
                continue
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=self.absolute_url(link),
                    title=(item.findtext("title") or "").strip()
                    or f"Chapter {len(novel.chapters) + 1}",
                )
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("div.np-chapter__content.np-reader-content")
        if not body:
            chapter.body = ""
            return
        for bad in body.select(
            ".np-ad, script, .np-chapter__nav, .np-chapter__comments, "
            ".np-comments, .np-reader-bar, .np-copyright, .adsbygoogle"
        ):
            bad.extract()
        chapter.body = self.cleaner.extract_contents(body)
