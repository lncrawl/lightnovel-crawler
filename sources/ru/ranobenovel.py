"""Ranobe-Novels (ranobe-novels.ru) - Russian fan translations, mostly by
GoblinTeam and similar teams (credited in titles and tags). WordPress theme:
novel pages are server-rendered, chapter lists come from a theme AJAX endpoint,
and search uses a theme JSON endpoint. Bodies are free without login."""

import logging
from typing import List

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)
chapter_ajax_url = "https://ranobe-novels.ru/wp-content/themes/ranobe-novels/template-parts/category/chapters-query.php"
search_url = "https://ranobe-novels.ru/wp-content/themes/ranobe-novels/template-parts/queries/get-search-results.php"


class RanobeNovel(CrawlerTemplate):
    base_url = [
        "https://ranobe-novels.ru/",
        "https://www.ranobe-novels.ru/",
    ]
    language = "ru"
    can_search = True

    def search(self, query: str) -> List[SearchResult]:
        logger.debug("Searching for %s", query)

        data = {"search_query": query, "sort": "new", "completed": "false"}
        response = self.scraper.submit_form(search_url, data=data)
        if not response.ok:
            logger.error("Failed to get search results: %s", response.text)
            return []

        results: List[SearchResult] = []
        payload = response.json()

        if not payload or "data" not in payload:
            logger.warning("No search results found")
            return results

        for novel in payload["data"]:
            # https://ranobe-novels.ru/voinskoe-edinstvo/ -> https://ranobe-novels.ru/ranobe/voinskoe-edinstvo/
            novel_url = self.absolute_url(
                f"/ranobe/{novel['cat_link'].split('/')[-2]}/",
                page_url=self.scraper.origin,
            )
            results.append(
                SearchResult(
                    title=novel["cat_title"],
                    url=novel_url,
                    info=f"Chapters: {novel['chapters']} | Author: {novel.get('author', 'Unknown')}",
                    cover=self.absolute_url(
                        novel.get("cat_img") or "", page_url=self.scraper.origin
                    ),
                )
            )

        return results

    def read_novel(self, novel: Novel) -> None:
        logger.debug("Visiting %s", novel.url)
        soup = self.scraper.get_soup(novel.url)

        possible_title = require(soup.select_one("h2.category-title a"), "novel title", novel.url)
        novel.title = possible_title.text.strip()
        logger.info("Novel title: %s", novel.title)

        possible_image = soup.select_one("img.category-img") or soup.select_one(
            'img[itemprop="image"]'
        )
        if possible_image and possible_image.get("src"):
            novel.cover_url = self.absolute_url(possible_image["src"])
        logger.info("Novel cover: %s", novel.cover_url)

        novel.author = ", ".join(
            [span.text.strip() for span in soup.select('span[itemprop="creator"]')]
        )
        logger.info("%s", novel.author)

        possible_synopsis = soup.select_one("div.category-exerpt.description")
        if possible_synopsis:
            novel.synopsis = self.cleaner.extract_contents(possible_synopsis)
        logger.info("Novel synopsis: %s", novel.synopsis)

        # Genres, type and translator credit (e.g. "Перевод GoblinTeam").
        novel.tags = [a.get_text(" ", strip=True) for a in soup.select(".post_tags a")]

        status_tag = soup.select_one("span.cat-status .completed")
        if status_tag:
            novel.status = (
                NovelStatus.completed
                if "завершен" in status_tag.get_text(strip=True).lower()
                else NovelStatus.ongoing
            ).value

        alternate = soup.select_one(
            'link[rel="alternate"][type="application/json"][href*="/wp-json/wp/v2/categories/"]'
        )
        if not alternate:
            logger.error("No category ID found in the novel page")
            return
        cat_id = str(alternate["href"]).split("/")[-1]
        limit = 9999
        offset = 0

        response = self.scraper.submit_form(
            chapter_ajax_url,
            data={
                "cat_id": cat_id,
                "limit": limit,
                "offset": offset,
                "query": "",
            },
        )
        if not response.ok:
            logger.error("Failed to fetch chapters: %s", response.text)
            return
        data = response.json()
        if not data:
            logger.error("No chapters found for category ID %s", cat_id)
            return

        # The endpoint returns newest first; reverse to reading order.
        data.reverse()
        seen = set()
        for item in data:
            url = self.absolute_url(f"/{item['post_name']}/", page_url=novel.url)
            if url in seen:
                continue
            seen.add(url)
            novel.add_chapter(title=item["post_title"].strip(), url=url)
        logger.info("Found %d chapters", len(novel.chapters))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        contents = soup.select_one("#js-full-content")
        if not contents:
            logger.warning("No chapter body at %s", chapter.url)
            chapter.body = ""
            return
        chapter.body = self.cleaner.extract_contents(contents)
