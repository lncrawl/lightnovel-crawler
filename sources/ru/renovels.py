from html import escape
import logging
import re
from typing import Any, List, Set
from urllib.parse import quote_plus

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
)
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)

# The API glues a "new" badge onto the name of recent chapters ("1 - 3новое").
_NEW_BADGE_RE = re.compile(r"(?<=\S)новое$")

_STATUS_NAMES = [
    ("закончен", NovelStatus.completed.value),
    ("завершен", NovelStatus.completed.value),
    ("онгоинг", NovelStatus.ongoing.value),
    ("выпуск", NovelStatus.ongoing.value),
    ("продолж", NovelStatus.ongoing.value),
    ("приостанов", NovelStatus.hiatus.value),
    ("заморож", NovelStatus.hiatus.value),
]

# api.renovels.org is DDoS-Guarded/geo-blocked; the same API is reachable
# anonymously through the renovels.org proxy, so route every call there.
api_base = "https://renovels.org/api"
chapters_api = (
    api_base + "/v2/titles/chapters/?branch_id={}&ordering=-index&user_data=1&count=100&page={}"
)


class RenovelsCrawler(CrawlerTemplate):
    base_url = ["https://renovels.org/"]
    can_search = True

    def search(self, query: str) -> List[SearchResult]:
        data = self.scraper.get_json(f"{api_base}/search/?query={quote_plus(query)}&count=10")
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for item in data.get("content", []):
            slug = item.get("dir")
            if not slug or slug in seen:
                continue
            seen.add(slug)
            results.append(
                SearchResult(
                    title=item.get("secondary_name")
                    or item.get("main_name")
                    or item.get("en_name")
                    or "",
                    url=f"{self.scraper.origin.rstrip('/')}/novel/{slug}",
                    cover=self.absolute_url((item.get("img") or {}).get("high") or ""),
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        # Site migrated off __NEXT_DATA__; read the public JSON API instead.
        slug = novel.url.rstrip("/").split("/novel/")[-1].split("/")[0]
        content = self.scraper.get_json(f"{api_base}/titles/{slug}/")["content"]

        novel.title = (
            (content.get("secondary_name") or content.get("main_name") or "").split("[")[0].strip()
        )
        logger.info("Novel title: %s", novel.title)

        # Plain text, one paragraph per line.
        novel.synopsis = "".join(
            f"<p>{escape(line.strip())}</p>"
            for line in (content.get("description") or "").splitlines()
            if line.strip()
        )
        logger.info("Novel synopsis length: %s", len(novel.synopsis))

        status_name = str((content.get("status") or {}).get("name") or "").lower()
        novel.status = next(
            (value for key, value in _STATUS_NAMES if key in status_name),
            NovelStatus.unknown.value,
        )

        cover = (content.get("img") or {}).get("high")
        if cover:
            novel.cover_url = self.scraper.origin.rstrip("/") + cover
        logger.info("Novel cover: %s", novel.cover_url)

        novel.alternative_titles = [
            name.strip() for name in (content.get("another_name") or "").split("/") if name.strip()
        ]

        novel.tags = [
            genre["name"]
            for genre in (content.get("genres") or []) + (content.get("categories") or [])
            if isinstance(genre, dict) and genre.get("name")
        ]

        branches = content.get("branches") or []
        branches = require(branches or None, "chapter branches", novel.url)
        novel_id = branches[0]["id"]

        page = 1
        pre_chapters: List[Any] = []
        while True:
            chapters = self.scraper.get_json(chapters_api.format(novel_id, page))["results"]
            pre_chapters.extend(chapters)

            if not chapters or chapters[-1]["index"] == 1:
                break
            page += 1

        for chapter in reversed(pre_chapters):
            chap_name = _NEW_BADGE_RE.sub("", chapter.get("name") or "").strip()
            if chap_name == f"{chapter.get('tome')} - {chapter.get('chapter')}":
                # Bare "tome - chapter" label, no chapter name behind it.
                chap_name = ""
            novel.add_chapter(
                title=chap_name,
                url=f"https://renovels.org/novel/{slug}/{chapter['id']}",
                chapter_id=chapter["id"],
            )

        logger.warning(
            "NOTICE: The site blocks the connection after 1400 chapters. "
            "It is recommended not to download more than 1300 chapters at one time."
        )

    def download_chapter(self, chapter: Chapter) -> None:
        data = self.scraper.get_json(f"{api_base}/v2/titles/chapters/{chapter['chapter_id']}/")
        content = data.get("content") or ""
        soup = self.scraper.make_soup(content)
        # Read the <body> only; the document wrapper would leak into the text.
        chapter.body = self.cleaner.extract_contents(soup.body or soup)
