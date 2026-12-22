import logging
import re
from typing import List

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.madara import MadaraTemplate

logger = logging.getLogger(__name__)

_STATUSES = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.hiatus.value,
    "canceled": NovelStatus.hiatus.value,
    "cancelled": NovelStatus.hiatus.value,
}

# Inline watermark "#please...wondernovels.com", plain or Cloudflare-obfuscated
WATERMARK_RE = re.compile(
    r"#\s*(?:please[\w.-]*?wondernovels?\.com|<a [^>]*email-protection[^>]*>.*?</a>)",
    re.IGNORECASE,
)


def _is_junk(p: PageSoup) -> bool:
    """Empty paragraph, or the aggregator block linking to the Patreon."""
    text = p.get_text(" ", strip=True)
    if not text and not p.find("img"):
        return True
    return bool(
        re.match(r"[\s>]*more chapters:", text, re.IGNORECASE) and "patreon" in text.lower()
    )


class WonderNovels(MadaraTemplate):
    base_url = "https://wondernovels.com/"
    can_search = True

    def build_search_url(self, query: str) -> str:
        query = query.lower().replace(" ", "+")
        return f"{self.scraper.origin}?s={query}&post_type=wp-manga"

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        a = soup.select_one(".post-title h3 a")
        if not a:
            raise LNException("search result link")
        latest = soup.select_one(".latest-chap .chapter a")
        votes = soup.select_one(".rating .total_votes")
        return SearchResult(
            title=a.text.strip(),
            url=self.absolute_url(a.get("href")),
            info=" | ".join(x.text.strip() for x in (latest, votes) if x),
            cover=self.image_url(soup.select_one(".tab-thumb img")),
        )

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        names = [a.text.strip() for a in soup.select('.author-content a[href*="translator"]')]
        if names:
            novel.author = ", ".join(names)
            return
        author = soup.select_one('.post-content_item h5:-soup-contains("Author")')
        if author:
            content = author.next_sibling
            if content:
                novel.author = content.get_text(strip=True)
        else:
            match = re.search(
                r'"author"\s*:\s*\{[^}]*"name"\s*:\s*"([^"]+)"',
                str(soup),
            )
            if match:
                novel.author = match.group(1)

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        novel.genres = [
            a.text.strip() for a in soup.select(".genres-content a[rel='tag']") if a.text.strip()
        ]

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = [
            a.text.strip() for a in soup.select(".tags-content a[rel='tag']") if a.text.strip()
        ]

    def _info_entries(self, soup: PageSoup) -> List[PageSoup]:
        out: List[PageSoup] = []
        for node in soup.select(".post-content_item"):
            heading = node.select_one(".summary-heading h5")
            content = node.select_one(".summary-content")
            if heading and content:
                out.append(node)
        return out

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        for node in self._info_entries(soup):
            heading = node.select_one(".summary-heading h5")
            content = node.select_one(".summary-content")
            if "alternative" not in heading.get_text(strip=True).lower():
                continue
            novel.alternative_titles = [
                part.strip()
                for part in re.split(r"\n|,", content.get_text(" ", strip=True))
                if part.strip()
            ]

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        for node in self._info_entries(soup):
            heading = node.select_one(".summary-heading h5")
            content = node.select_one(".summary-content")
            if heading.get_text(strip=True).lower() != "status":
                continue
            status = content.get_text(strip=True).lower()
            novel.status = _STATUSES.get(status, NovelStatus.unknown.value)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".summary__content")
        novel.synopsis = self.cleaner.extract_contents(tag) if tag else ""

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        paragraphs = [str(p) for p in soup.select("p") if not _is_junk(p)]
        chapter.body = WATERMARK_RE.sub("", "".join(paragraphs))
