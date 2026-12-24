# -*- coding: utf-8 -*-
import json
import logging

from lncrawl.core import SearchResult, SoupTemplate

logger = logging.getLogger(__name__)


class WuxiaClick(SoupTemplate):
    base_url = ["https://wuxia.click/"]
    can_search = True

    chapter_body_selector = "#chapter-content"

    def build_search_url(self, query):
        return self.scraper.origin + "search/" + query

    @staticmethod
    def get_json_data(s):
        return json.loads(
            s.find("script", id="__NEXT_DATA__", type="application/json").contents[0]
        )["props"]["pageProps"]

    def search(self, query):
        soup = self.scraper.get_soup(self.build_search_url(query))
        novels = self.get_json_data(soup)["result"]["items"]

        return [
            SearchResult(
                novel["title"],
                self.scraper.origin + "novel/" + novel["slug"],
                f"Latest: {novel['latestChapterNumber']}",
            )
            for novel in novels
        ]

    def read_novel(self, novel):
        url = self.build_novel_url(novel)
        soup = self.scraper.get_soup(url)
        data = self.get_json_data(soup)
        novel_data: dict = data["novel"]

        novel.title = novel_data.get("title", "") or "No novel title"
        logger.info("Novel title: %s", novel.title)

        novel.author = novel_data.get("author", {}).get("name", "") or "Unknown author"
        logger.info("Novel author: %s", novel.author)

        novel.cover_url = novel_data.get("coverOriginal", "")
        logger.info("Novel cover: %s", novel.cover_url)

        novel.synopsis = novel_data.get("description", "")
        logger.info("Novel synopsis: %s", novel.synopsis)

        novel.tags = [
            d["name"]
            for d in novel_data.get("genres", []) + novel_data.get("tags", [])
            if d.get("name")
        ]
        logger.info("Novel tags: %s", novel.tags)

        novel.language = novel_data.get("originalLanguage", "")
        logger.info("Novel language: %s", novel.language)

        chap_tocs = []
        for toc_range in data["toc"]["ranges"]:
            toc_request = json.dumps(
                {"json": {"novelId": novel_data["id"], "page": toc_range["page"]}}
            )
            # it may be possible to batch all ranges in one request, as the API accepts
            # params={"batch": 1, "input": json.dumps({0: <pack as written>}}
            # but with batch > 1 and additional inputs (as either dict or list) request fails
            resp = self.scraper.get_json(
                self.scraper.origin + "api/trpc/novel.toc", params={"input": toc_request}
            )
            chap_data = resp["result"]["data"]["json"]["items"]
            chap_tocs.extend(chap_data)

        chap_base_url = self.scraper.origin + "chapter/" + novel_data["slug"] + "-%s"
        for chap_toc in chap_tocs:
            novel.add_chapter(
                chap_toc["number"], chap_base_url % chap_toc["number"], chap_toc["title"]
            )
