import logging
import re
from typing import List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


class XiaowazCrawler(CrawlerTemplate):
    base_url = ["https://xiaowaz.fr/"]
    language = "fr"
    can_search = True

    def initialize(self) -> None:
        self.cleaner.bad_css.update([".abh_box_business", ".footnote_container_prepare"])

    def search(self, query: str) -> List[SearchResult]:
        data = self.scraper.get_json(
            f"{self.scraper.origin.rstrip('/')}/wp-json/wp/v2/pages"
            f"?search={quote_plus(query)}&per_page=20&_fields=title,link"
        )
        prefixes = ("/series-en-cours/", "/series-abandonnees/", "/oeuvres-originales/")
        return [
            SearchResult(title=item["title"]["rendered"], url=item["link"])
            for item in data
            if any(p in item["link"] for p in prefixes)
        ]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        title_tag = soup.select_one("h1.card_title")
        if not title_tag:
            raise LNException("No title found")

        novel.title = title_tag.text.strip()

        entry = soup.select_one(".entry-content")

        image_tag = soup.select_one(".entry-content img")
        if image_tag:
            novel.cover_url = self.absolute_url(image_tag["src"])

        logger.info("Novel cover: %s", novel.cover_url)

        if entry:
            for heading in entry.select("h4, h5"):
                label = heading.get_text(strip=True).rstrip(":").strip().lower()
                value = heading.next_sibling
                if not value:
                    continue
                if label == "auteur":
                    novel.author = value.get_text(strip=True)
                elif label == "genres":
                    novel.genres = [
                        g.strip() for g in value.get_text(strip=True).split(",") if g.strip()
                    ]
                elif label == "synopsis":
                    novel.synopsis = self.cleaner.extract_contents(
                        self.scraper.make_soup(str(value))
                    )

            for strong in entry.select("strong"):
                text = strong.get_text(strip=True)
                parent = strong.parent
                if not parent:
                    continue
                if text.startswith("Auteur"):
                    author = parent.get_text(" ", strip=True).split(":", 1)[-1].strip()
                    if author:
                        novel.author = author
                elif text.startswith("Nom utilisé"):
                    nom = parent.get_text(" ", strip=True).split(":", 1)[-1].strip()
                    if nom:
                        novel.alternative_titles = [re.sub(r"\s+", " ", nom)]

            first_p = entry.find("p")
            if first_p:
                alternatives = list(novel.alternative_titles or [])
                raw = first_p.get_text(" ", strip=True)
                for part in re.split(r"\s{2,}", raw):
                    part = re.sub(r"\s+", " ", part).strip()
                    if part and part not in alternatives:
                        alternatives.append(part)
                novel.alternative_titles = alternatives

        logger.info("Novel author: %s", novel.author)
        logger.info("Novel genres: %s", novel.genres)

        for a in soup.select(".entry-content a[href*='/articles/']"):
            novel.add_chapter(
                title=a.text.strip(),
                url=self.absolute_url(a["href"], page_url=novel.url),
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        contents = soup.select_one(".entry-content")
        if not contents:
            chapter.body = ""
            return
        self.cleaner.clean_contents(contents)
        chapter.body = str(contents)
