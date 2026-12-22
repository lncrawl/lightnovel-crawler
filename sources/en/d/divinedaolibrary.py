import logging
import re
from typing import Iterable, List, Optional
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.core.models import parse_status
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)


class DivineDaoLibrary(Crawler):
    base_url = "https://www.divinedaolibrary.com/"
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self._home()}?s={quote_plus(query)}")
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "")
            if not re.match(r"^https?://www\.divinedaolibrary\.com/story/[^/]+/$", str(href or "")):
                continue
            if href in seen:
                continue
            seen.add(href)
            card = a.closest("li.card")
            cover = image_url(self, card.select_one("img")) if card else ""
            results.append(SearchResult(title=a.get_text(strip=True), url=href, cover=cover))
        return results

    def _parse_summary(self, summary: PageSoup, novel: Novel) -> None:
        # The summary holds "Author:", "Raws:", "Other Names" and "Description"
        # blocks in that order. The "by" link under the title is the uploader
        # account (the translator team), not the author.
        if not summary:
            return
        alt_titles: List[str] = []
        paragraphs: List[str] = []
        section = ""
        for el in summary.find_all(recursive=False):
            if el.name == "h3":
                label, _, value = el.get_text(" ", strip=True).partition(":")
                section = label.strip().lower()
                value = value.strip()
                if section == "author" and value:
                    novel.author = value
                elif section == "raws" and value:
                    alt_titles.append(value)
            elif section == "other names":
                alt_titles.extend(el.get_text(" ", strip=True).split(","))
                section = ""
            elif section == "description" and el.name == "p":
                text = el.get_text(" ", strip=True)
                if text:
                    paragraphs.append(text)
        novel.alternative_titles = [t.strip() for t in dict.fromkeys(alt_titles) if t.strip()]
        novel.synopsis = "\n".join(paragraphs)

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        title = soup.select_one("h1")
        if title:
            novel.title = title.get_text(strip=True)
        logger.info("Novel title: %s", novel.title)

        self._parse_summary(soup.select_one("section.story__summary"), novel)
        logger.info("Novel author: %s", novel.author)

        status = soup.select_one("span.story__status")
        if status:
            novel.status = (
                parse_status(status.get_text(strip=True).lower()) or NovelStatus.unknown.value
            )

        cover = soup.select_one("img.story__thumbnail-image")
        if cover:
            novel.cover_url = self.absolute_url(str(cover.get("src") or ""))
        logger.info("Novel cover: %s", novel.cover_url)

        novel.genres = [
            tag.get_text(strip=True)
            for tag in soup.select(".story__taxonomies .tag-pill")
            if tag.get_text(strip=True)
        ]
        novel.tags = [
            tag.get_text(strip=True)
            for tag in soup.select(".story__tags-and-warnings .tag-pill")
            if tag.get_text(strip=True)
        ]
        logger.info("Novel genres: %s", novel.genres)
        logger.info("Novel tags: %s", novel.tags)

        if not novel.synopsis:
            desc = soup.select_one('meta[property="og:description"]')
            if desc:
                novel.synopsis = str(desc.get("content") or "")
        logger.info("Novel synopsis: %s", novel.synopsis)

        # Chapters are listed in volume groups; the last group, "unassigned",
        # holds the chapters the site has not put in a volume.
        volume_id = 0
        for group in soup.select("section.story__chapters div.chapter-group"):
            links = group.select("ol.chapter-group__list a[href]")
            if not links:
                continue
            vol: Optional[int] = None
            if group.get("id") != "chapter-group-unassigned":
                volume_id += 1
                vol = volume_id
                name = group.select_one("button.chapter-group__name span")
                vol_title = name.get_text(" ", strip=True) if name else ""
                vol_title = re.sub(
                    r"\s*\((?:complete|completed|ongoing|hiatus)\)$",
                    "",
                    vol_title,
                    flags=re.IGNORECASE,
                )
                novel.add_volume(id=vol, title=vol_title or f"Volume {vol}")
            for a in links:
                novel.add_chapter(
                    title=a.get_text(strip=True),
                    url=self.absolute_url(str(a.get("href") or "")),
                    volume=vol,
                )

        if not novel.chapters:
            for a in soup.select("section.story__chapters a[href]"):
                novel.add_chapter(
                    title=a.get_text(strip=True),
                    url=self.absolute_url(str(a.get("href") or "")),
                )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        contents = soup.select_one(".chapter__content") or soup.select_one(
            "article.chapter__article"
        )
        if contents:
            self.cleaner.clean_contents(contents)
            chapter.body = str(contents)
        else:
            chapter.body = ""

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
