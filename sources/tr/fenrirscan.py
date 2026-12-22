import json
import logging
import re
from typing import List, Tuple

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)

logger = logging.getLogger(__name__)

# Creator promo closing many chapters (Webnovel / Patreon / social follow).
PROMO_LINK_RE = re.compile(
    r"patreon|discord|instagram|ko-fi|twitter|x\.com|facebook|tiktok|youtube|t\.me|telegram|webnovel",
    re.IGNORECASE,
)
SEPARATOR_RE = re.compile(r"^\*{3,}$")


def _promo_tail(paragraphs: List[PageSoup]) -> List[PageSoup]:
    """Paragraphs of the creator promo closing a chapter, or [].

    The promo follows the last "*****" break: a short tail naming a platform.
    Matched on text, since stored bodies no longer keep link hrefs.
    """
    breaks = [i for i, p in enumerate(paragraphs) if SEPARATOR_RE.match(p.get_text(strip=True))]
    if not breaks:
        return []
    tail = paragraphs[breaks[-1] :]
    if (
        len(tail) <= 12
        and any(PROMO_LINK_RE.search(p.get_text(" ")) for p in tail)
        and all(len(p.get_text(strip=True)) <= 250 for p in tail[1:])
    ):
        return tail
    return []


class FenrirScans(CrawlerTemplate):
    base_url = ["https://fenrirscans.com/"]
    search_url = "https://fenrirscans.com/wp-admin/admin-ajax.php"
    has_manga = False
    has_mtl = False
    can_search = True

    def _starlab_ajax(self, soup: PageSoup) -> Tuple[str, str]:
        # The StarLab theme exposes its AJAX url + nonce in a starlab_ajax object.
        match = re.search(r"starlab_ajax\s*=\s*(\{.*?\});", str(soup), re.DOTALL)
        if not match:
            return self.search_url, ""
        data = json.loads(match.group(1))
        return data.get("ajax_url", self.search_url), data.get("nonce", "")

    def search(self, query: str) -> List[SearchResult]:
        """
        Uses the site's live search AJAX endpoint to find novels.
        """
        soup = self.scraper.get_soup(self.scraper.origin)
        ajax_url, nonce = self._starlab_ajax(soup)
        data = {
            "action": "live_search_novels",
            "search_term": query,
            "post_type": "novel",
            "nonce": nonce,
        }
        response = self.scraper.post(ajax_url, data=data)
        novels: List[SearchResult] = []
        try:
            results = response.json()["data"]["results"]
        except (KeyError, TypeError, ValueError):
            return novels
        for item in results:
            title = item.get("title")
            url = item.get("link")
            if title and url:
                novels.append(
                    SearchResult(
                        title=title,
                        url=self.absolute_url(url),
                        cover=self.absolute_url(item.get("thumbnail") or ""),
                    )
                )
        return novels

    def read_novel(self, novel: Novel) -> None:
        """
        Parses novel metadata and chapter list from the novel page.
        """
        soup = self.scraper.get_soup(novel.url)
        # Metadata
        title = soup.find("h1")
        if title:
            novel.title = title.text.strip()

        # Synopsis
        # The page holds a short and a full copy of the blurb plus show-more buttons.
        summary = (
            soup.select_one(".description-full")
            or soup.select_one(".description-short")
            or soup.select_one(".novel-description")
        )
        if summary:
            for button in summary.select(".show-more-btn, .show-less-btn"):
                button.decompose()
            novel.synopsis = self.cleaner.extract_contents(summary)

        # Status: <a class="status-badge status-ongoing">Devam Ediyor</a>
        badge = soup.select_one(".status-badge")
        badge_classes = str(badge.get("class") or "").split() if badge else []
        if "status-completed" in badge_classes:
            novel.status = NovelStatus.completed.value
        elif "status-ongoing" in badge_classes:
            novel.status = NovelStatus.ongoing.value
        elif "status-hiatus" in badge_classes:
            novel.status = NovelStatus.hiatus.value

        # Cover
        cover = soup.find("img", {"class": "wp-post-image"})
        if cover:
            novel.cover_url = self.absolute_url(cover.get("src") or "")
        # Tags/Genres
        # "+N" is a genre-more button, not a genre: skip it
        tags: List[str] = []
        for tag in soup.select(".novel-genres-main a, a.genre-tag-main"):
            text = tag.text.strip()
            if re.fullmatch(r"\+\d+", text):
                continue
            tags.append(text)
        if tags:
            novel.tags = tags

        # Author
        author = soup.select_one(".novel-author, .author-link")
        if author:
            novel.author = author.text.replace("Yazar:", "").strip()

        # Chapters are lazy-loaded: pull them from the theme's AJAX endpoint.
        ajax_url, nonce = self._starlab_ajax(soup)
        novel_match = re.search(r'data-novel-id="(\d+)"', str(soup)) or re.search(
            r"postid-(\d+)", str(soup)
        )
        if not novel_match:
            return
        novel_id = novel_match.group(1)

        page = 1
        while True:
            response = self.scraper.post(
                ajax_url,
                data={
                    "action": "get_all_novel_chapters",
                    "novel_id": novel_id,
                    "page": page,
                    "nonce": nonce,
                },
            )
            try:
                data = response.json()["data"]
            except (KeyError, TypeError, ValueError):
                break
            for item in data.get("chapters", []):
                novel.add_chapter(
                    url=self.absolute_url(item["value"]),
                    title=item["text"],
                )
            if not data.get("has_more") or page >= data.get("total_pages", page):
                break
            page += 1

    def download_chapter(self, chapter: Chapter) -> None:
        """
        Downloads the body of a single chapter.
        """
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        # Theme update: content moved from #readerarea to .chapter-content
        content = soup.select_one(".chapter-content") or soup.select_one(".chapter-content-wrapper")
        if not content:
            logger.error("No content found for chapter: %s", chapter.url)
            chapter.body = ""
            return
        # Creator promo closes some chapters (see _promo_tail).
        for p in _promo_tail(content.find_all("p")):
            p.decompose()
        chapter.body = self.cleaner.extract_contents(content)
