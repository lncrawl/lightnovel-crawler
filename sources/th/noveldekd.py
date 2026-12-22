"""Novel Dek-D (novel.dek-d.com), Thailand's largest novel platform.

Two open JSON APIs back the reader:

* ``api.niyaydd.com`` - novel metadata;
* ``www.dek-d.com/api/v3.0`` - chapter list and chapter body.

Novel links exposed by the site are ``writer.dek-d.com/<user>/writer/view.php?id=<n>``
(and ``viewlongc.php`` for a chapter).  Only the numeric id matters; the actual
pages are never fetched.
"""

from html import unescape
import logging
import re
from typing import Iterable, List
from urllib.parse import quote

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.utils.source_tools import image_url, require

logger = logging.getLogger(__name__)

DETAIL_API = "https://api.niyaydd.com"
CHAPTER_API = "https://www.dek-d.com/api/v3.0"
# Platform promo added to the end of many chapters (shelf/comment appeal) and
# the cross-promo of another novel (on the info chapter).
PROMO_MARKERS = ("กดเก็บเข้าชั้น", "อยากอ่านเรื่องนี้ จิ้มได้เลย")


class NovelDekDCrawler(CrawlerTemplate):
    base_url = [
        "https://novel.dek-d.com/",
        "https://writer.dek-d.com/",
    ]
    language = "th"
    has_manga = False
    has_mtl = False
    can_search = True

    def initialize(self) -> None:
        self.scraper.headers["Origin"] = "https://novel.dek-d.com"

    # -- helpers ------------------------------------------------------- #

    @staticmethod
    def _novel_id(url: str) -> str:
        match = re.search(r"[?&]id=(\d+)", url or "")
        if not match:
            match = re.search(r"/novel/(\d+)", url or "")
        if not match:
            match = re.search(r"(\d{4,})", url or "")
        return match.group(1) if match else ""

    def _cards(self, soup) -> List[SearchResult]:
        results: List[SearchResult] = []
        for card in soup.select("article.writer-novel-full-card"):
            link = card.select_one("a[href*='writer/view.php?id=']")
            if not link:
                continue
            raw_title = str(link.get("title") or link.get_text(strip=True))
            title = re.sub(r"^อ่านนิยายเรื่อง", "", raw_title).strip()
            url = self.absolute_url(link["href"])
            if title and url:
                cover = image_url(self, card.select_one(".header__cover img"))
                results.append(SearchResult(title=title, url=url, cover=cover))
        return results

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        url = (
            "https://novel.dek-d.com/search/?category=0_-1&language=ALL&other=ALL"
            f"&product=novel&rate=ALL&sort=UPDATE&status=ALL&textMode=all&type=ALL"
            f"&text={quote(query)}"
        )
        return self._cards(self.scraper.get_soup(url))

    # -- novel details ------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        novel_id = self._novel_id(novel.url)
        novel_id = require(novel_id, "novel id", novel.url)

        data = self.scraper.get_json(f"{DETAIL_API}/novel/{novel_id}")["data"]

        novel.title = unescape(data.get("title") or "").strip()
        novel.synopsis = unescape(data.get("description") or "")
        cover = (data.get("thumbnail") or {}).get("normal")
        if cover:
            novel.cover_url = str(cover)
        # state.end is set by the author when the story is finished
        ended = bool((data.get("state") or {}).get("end"))
        novel.status = NovelStatus.completed.value if ended else NovelStatus.ongoing.value

        owners = data.get("owners") or []
        novel.author = ", ".join(
            filter(
                None,
                (unescape(o.get("alias") or o.get("username") or "") for o in owners),
            )
        )
        # "นิยาย" is the generic "novel" type label, not a tag
        novel.tags = [unescape(t) for t in (data.get("tags") or []) if t and t != "นิยาย"]
        genres: List[str] = []

        page = 1
        while page <= 2000:
            payload = (
                self.scraper.get_json(
                    f"{CHAPTER_API}/novel/{novel_id}/chapter/list?page={page}"
                ).get("data")
                or {}
            )
            for item in payload.get("list") or []:
                chapter_id = item.get("id")
                if chapter_id is None:
                    continue
                novel.add_chapter(
                    title=unescape(item.get("title") or "").strip()
                    or f"Chapter {item.get('order')}",
                    url=(
                        "https://writer.dek-d.com/dekdee/writer/viewlongc.php"
                        f"?id={novel_id}&chapter={chapter_id}"
                    ),
                )
                category = item.get("category") or {}
                for key in ("groupTitle", "mainTitle", "subTitle"):
                    value = category.get(key)
                    if value and value not in genres:
                        genres.append(value)

            info = payload.get("pageInfo") or {}
            if not info.get("hasNext"):
                break
            page += 1

        novel.genres = genres
        novel.chapters.sort(key=lambda c: c.id)
        logger.info("Found %d chapters", len(novel.chapters))

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        novel_id = self._novel_id(chapter.url)
        match = re.search(r"[?&]chapter=(\d+)", chapter.url or "")
        chapter_id = match.group(1) if match else ""
        if not (novel_id and chapter_id):
            chapter.body = ""
            return

        payload = (
            self.scraper.get_json(f"{CHAPTER_API}/novel/{novel_id}/chapter/{chapter_id}").get(
                "data"
            )
            or {}
        )
        chapter.body = self._strip_promos(str(payload.get("body") or ""))

    def _strip_promos(self, body: str) -> str:
        if not any(marker in body for marker in PROMO_MARKERS):
            return body
        soup = self.scraper.make_soup(body)
        for p in soup.find_all("p"):
            if not any(marker in p.get_text() for marker in PROMO_MARKERS):
                continue
            # the <hr> before the appeal and the recommendation image after it go too
            prev = p.previous_sibling
            if prev and prev.name == "hr":
                prev.decompose()
            nxt = p.next_sibling
            if nxt and nxt.name == "figure":
                nxt.decompose()
            p.decompose()
        return soup.body.inner_html if soup.body else soup.outer_html
