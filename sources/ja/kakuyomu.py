"""Kakuyomu (kakuyomu.jp) — Japanese web novels from the page's __NEXT_DATA__ state."""

import json
import logging
import re
from typing import Any, Iterable, List, Tuple, cast

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


class KakuyomuCrawler(SoupTemplate):
    base_url = "https://kakuyomu.jp/"
    language = "ja"
    can_search = True
    chapter_body_selector = ".widget-episodeBody"

    # -- search -------------------------------------------------------- #

    def select_search_item_list(self, query: str) -> Iterable[PageSoup]:
        home = self.scraper.origin.rstrip("/") + "/"
        soup = self.scraper.get_soup(f"{home}search?q={query}")
        seen = set()
        for a in soup.select('a[href^="/works/"]'):
            href = a.get("href")
            if not re.fullmatch(r"/works/\d+", str(href)):
                continue
            if href in seen:
                continue
            seen.add(href)
            yield a

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        title = soup.text
        heading = soup.tag.find_previous("h3") if soup.tag else None
        if heading:
            title = heading.get_text(" ", strip=True)
        return SearchResult(title=title, url=self.absolute_url(soup.get("href")))

    # -- novel info ---------------------------------------------------- #

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one("h1")
        if not tag:
            raise LNException("Missing novel title")
        novel.title = tag.text

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        # og:image is kakuyomu's generated share card, not the book cover.
        _, work = self._work_state(soup, novel.url)
        url = str(work.get("adminCoverImageUrl") or "")
        novel.cover_url = self.absolute_url(url) if url else ""

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one('[class*="WorkAuthorBox"] a[href^="/users/"]')
        if tag:
            novel.author = tag.text

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        genres: List[str] = []
        for a in soup.select('a[href^="/genres/"]'):
            text = a.text
            if text and text not in genres:
                genres.append(text)
        novel.genres = genres

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one('[class*="CollapseTextWithKakuyomuLinks_collapseText"]')
        novel.synopsis = self.cleaner.extract_contents(tag) if tag else ""

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        novel.edition = "Web Novel"
        novel.status = "Unknown"
        for item in soup.select('[class*="Meta_metaItem"]'):
            text = item.text
            if text.startswith("連載中"):
                novel.status = "Ongoing"
                break
            if text.startswith("完結"):
                novel.status = "Completed"
                break

    def _work_state(self, soup: PageSoup, url: str) -> Tuple[Any, Any]:
        cached = getattr(self, "_work_cache", None)
        if cached is not None and cached[0] is soup:
            return cast(Tuple[Any, Any], cached[1])

        tag = soup.select_one("script#__NEXT_DATA__")
        if not tag:
            raise LNException("Work page has no __NEXT_DATA__ state")
        try:
            data = json.loads(tag.text)
            state = data["props"]["pageProps"]["__APOLLO_STATE__"]
        except (ValueError, KeyError, TypeError):
            raise LNException("Unexpected work page state")
        work_id = re.search(r"/works/(\d+)", url)
        if not work_id:
            raise LNException("Unknown work id in novel url")
        work = state.get(f"Work:{work_id.group(1)}")
        if not isinstance(work, dict):
            raise LNException("Work missing from page state")
        self._work_cache = (soup, (state, work))
        return state, work

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        state, work = self._work_state(soup, novel.url)
        match = re.search(r"/works/(\d+)", novel.url)
        if not match:
            raise LNException("Unknown work id in novel url")
        work_id = match.group(1)
        chap_id = 0
        vol_id = 0
        seen = set()
        for ref in work.get("tableOfContentsV2") or []:
            group = state.get(ref.get("__ref", ""))
            if not isinstance(group, dict):
                continue
            episodes = [state.get(e.get("__ref", "")) for e in group.get("episodeUnions") or []]
            episodes = [e for e in episodes if isinstance(e, dict) and e.get("id")]

            new_episodes: List[Tuple[str, Any]] = []
            for episode in episodes:
                url = self.absolute_url(f"/works/{work_id}/episodes/{episode['id']}")
                if url in seen:
                    continue
                seen.add(url)
                new_episodes.append((url, episode))
            if not new_episodes:
                continue

            heading = None
            if isinstance(group.get("chapter"), dict):
                heading = state.get(group["chapter"].get("__ref", ""))
            volume = None
            if isinstance(heading, dict):
                vol_id += 1
                volume = Volume(id=vol_id, title=heading.get("title") or "")
                novel.volumes.append(volume)

            for url, episode in new_episodes:
                chap_id += 1
                novel.chapters.append(
                    Chapter(
                        id=chap_id,
                        url=url,
                        title=episode.get("title") or "",
                        volume=volume.id if volume is not None else None,
                    )
                )

        total = work.get("publicEpisodeCount")
        if isinstance(total, int) and total != chap_id:
            logger.warning(f"Chapter list has {chap_id} of {total} episodes")

    # -- chapter body -------------------------------------------------- #

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            raise LNException("Missing chapter body")
        chapter.body = self.cleaner.extract_contents(soup)
