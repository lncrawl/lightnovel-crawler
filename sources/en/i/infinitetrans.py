import logging
import re
from typing import Iterable, List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler

logger = logging.getLogger(__name__)

SKIP_SLUGS = {"light-novels"}

_LINK_BAR_RE = re.compile(r"Previous Chapter|Next Chapter|Table of Contents")


def _drop_link_bars(root: PageSoup) -> None:
    for p in root.find_all("p"):
        text = p.get_text(" ", strip=True)
        if p.find("a") and len(text) < 150 and _LINK_BAR_RE.search(text):
            p.decompose()


class InfiniteNovelTranslations(Crawler):
    base_url = "https://infinitenoveltranslations.net/"
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self._home()}?s={quote_plus(query)}")
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "")
            match = re.match(r"^https?://infinitenoveltranslations\.net/([^/]+)/$", str(href or ""))
            if not match or match.group(1) in SKIP_SLUGS:
                continue
            if href in seen:
                continue
            seen.add(href)
            results.append(SearchResult(title=a.get_text(strip=True), url=href))
        return results

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        title = soup.select_one("h1.entry-title") or soup.select_one("h1")
        if title:
            novel.title = title.get_text(strip=True)
        logger.info("Novel title: %s", novel.title)

        # The blurb is the paragraphs at the top of the info box, before the
        # Japanese/English title block. The og:description meta is the post
        # byline ("Author » date » url") on some novels, so it is only a fallback.
        info_box = soup.select_one(".bs-card-box.padding-20")
        blurb: List[str] = []
        if info_box:
            for child in info_box.find_all(recursive=False):
                if child.name == "div":
                    break
                if child.name == "p" and child.get_text(strip=True):
                    blurb.append(child.get_text(" ", strip=True))
        if blurb:
            novel.synopsis = "\n".join(blurb)
        else:
            desc = soup.select_one('meta[property="og:description"]')
            if desc:
                novel.synopsis = str(desc.get("content") or "")
        logger.info("Novel synopsis: %s", novel.synopsis)

        cover = soup.select_one(".bs-card-box.padding-20 img[data-orig-file]") or soup.select_one(
            ".bs-card-box.padding-20 img"
        )
        if cover:
            novel.cover_url = self.absolute_url(
                str(cover.get("data-orig-file") or cover.get("data-src") or cover.get("src") or "")
            )
        logger.info("Novel cover: %s", novel.cover_url)

        author = soup.find("strong", string="Author")
        if author and author.tag is not None and author.tag.next_sibling:
            novel.author = str(author.tag.next_sibling).strip().lstrip(":：").strip()
        logger.info("Novel author: %s", novel.author)

        alt_titles: List[str] = []
        for label in ("Romaji Title", "Japanese Title"):
            node = soup.find("strong", string=label)
            if node and node.tag is not None and node.tag.next_sibling:
                value = str(node.tag.next_sibling).strip().strip(" :|：").strip()
                if value:
                    alt_titles.append(value)
        if alt_titles:
            novel.alternative_titles = alt_titles
        logger.info("Alternative titles: %s", novel.alternative_titles)

        seen = set()
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "").replace("http://", "https://")
            if not href.startswith(novel.url) or href.rstrip("/") == novel.url.rstrip("/"):
                continue
            if "/chapter" not in href or href in seen:
                continue
            seen.add(href)
            novel.add_chapter(title=a.get_text(strip=True), url=href)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        contents = soup.select_one(".hentry .bs-card-box") or soup.select_one(".hentry")
        if not contents:
            chapter.body = ""
            return
        self.cleaner.clean_contents(contents)
        _drop_link_bars(contents)
        chapter.body = str(contents)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
