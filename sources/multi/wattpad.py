import logging
import re
from time import time
from typing import List
from urllib.parse import quote_plus, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


class WattpadCrawler(CrawlerTemplate):
    base_url = [
        "https://www.wattpad.com/",
        "https://my.w.tt/",
    ]
    can_login = True
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def search(self, query: str) -> List[SearchResult]:
        # The API returns a serialized PHP array instead of JSON when the
        # request carries the JSON Accept header, so force a plain one.
        data = self.scraper.get_json(
            f"{self._home()}api/v3/stories?fields=stories(id,title,url,cover)"
            f"&query={quote_plus(query)}&limit=10",
            headers={"Accept": "*/*"},
        )
        return [
            SearchResult(
                title=s["title"],
                url=s["url"],
                cover=self.absolute_url(s.get("cover")),
            )
            for s in data["stories"]
        ]

    def login(self, username_or_email: str, password_or_token: str) -> None:
        resp = self.scraper.submit_form(
            f"{self._home()}login?nextUrl=/home",
            data={
                "username": username_or_email,
                "password": password_or_token,
            },
        )
        apiAuthKey = re.findall(r"wattpad\.apiAuthKey = '([^']+)';", resp.text)
        if not apiAuthKey:
            raise LNException("Failed to login")
        logger.info("authorization=%s", apiAuthKey[0])
        self.scraper.headers["authorization"] = apiAuthKey[0]

        data = self.scraper.get_json(
            f"{self._home()}api/v3/internal/current_user?fields=email,username,name",
        )
        logger.debug("current user: %s", data)
        if username_or_email.lower() != data["username"].lower():
            raise LNException("Failed to login")
        logger.info(
            "Logged in as %s[%s]<%s>",
            data["name"],
            data["username"],
            data["email"],
        )

    def read_novel(self, novel: Novel) -> None:
        search_id = re.compile(r"(\d+)")
        id_no = search_id.search(novel.url)
        if not id_no:
            raise LNException("No story ID found")
        response = self.scraper.get(f"{self._home()}api/v3/stories/{id_no.group()}")
        story_info = response.json()

        novel.title = story_info["title"]
        logger.info("Novel title: %s", novel.title)

        novel.synopsis = story_info.get("description") or ""
        logger.info("Novel synopsis length: %s", len(novel.synopsis))

        novel.tags = list(story_info.get("tags") or [])
        completed = story_info.get("completed")
        if completed is None:
            novel.status = NovelStatus.unknown.value
        else:
            novel.status = (NovelStatus.completed if completed else NovelStatus.ongoing).value
        logger.info("Novel tags: %s", novel.tags)

        novel.cover_url = self.absolute_url(story_info["cover"])
        logger.info("Novel cover: %s", novel.cover_url)

        novel.author = story_info["user"]["name"]
        logger.info("Novel author: %s", novel.author)

        for a in story_info["parts"]:
            novel.add_chapter(
                url=self.absolute_url(a["url"]),
                title=a["title"],
            )

    def download_chapter(self, chapter: Chapter) -> None:
        chapter_id = urlparse(chapter.url).path.split("-")[0].strip("/")
        info_url = (
            f"{self._home()}v4/parts/{chapter_id}"
            f"?fields=id,title,pages,text_url&_={int(time() * 1000)}"
        )

        logger.info("Getting info %s", info_url)
        response = self.scraper.get(info_url)
        data = response.json()
        chapter.title = data["title"]
        text_url = data["text_url"]["text"]

        logger.info("Getting text %s", text_url)
        response = self.scraper.get(text_url)
        text = response.content.decode("utf8")
        chapter.body = re.sub(r'<p data-p-id="[a-f0-9]+">', "<p>", text)
