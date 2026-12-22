from typing import Dict

from lncrawl.core import Novel, NovelStatus, PageSoup
from lncrawl.templates.wordpress import WordpressTemplate

_STATUSES = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "on hold": NovelStatus.hiatus.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.hiatus.value,
    "canceled": NovelStatus.hiatus.value,
    "cancelled": NovelStatus.hiatus.value,
}


class LightNovelHeaven(WordpressTemplate):
    base_url = "https://lightnovelheaven.com/"
    madara_body_from_paragraphs = True
    madara_search_quote_mode = "quote_plus"

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        authors = soup.select(".author-content a")
        if len(authors) == 2:
            novel.author = f"{authors[0].text} ({authors[1].text})"
        elif authors:
            novel.author = authors[0].text

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = [tag.get_text(strip=True) for tag in soup.select(".genres-content a")]
        if any(tag.lower() == "adult" for tag in novel.tags):
            novel.is_adult = True

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        synopsis = soup.select_one(".summary__content") or soup.select_one(".description-summary")
        if not synopsis:
            novel.synopsis = ""
            return
        for h3 in synopsis.select("h3"):
            h3.extract()
        novel.synopsis = self.cleaner.extract_contents(synopsis)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        details: Dict[str, str] = {}
        for item in soup.select(".post-content_item"):
            heading = item.select_one(".summary-heading")
            content = item.select_one(".summary-content")
            if heading and content:
                details[heading.get_text(" ", strip=True).lower()] = content.get_text(
                    " ", strip=True
                )
        alternative = details.get("alternative", "")
        if alternative and alternative.lower() != "n/a":
            novel.alternative_titles = [alternative]
        novel_type = details.get("type", "")
        if novel_type:
            novel.edition = novel_type.split("(")[0].strip()
        status = details.get("status", "")
        if status:
            novel.status = _STATUSES.get(status.lower(), NovelStatus.unknown.value)
