"""Neopage (neopage.com) — Japanese web novels.

Route: native JSON APIs for the catalog and the chapter list; the chapter
body itself is a signed protobuf fetch made by the page's JS, so bodies are
rendered with ``render_soup``. Locked chapters (``vip_flag``) are skipped.
"""

import logging
import re
from typing import Any, Dict, Iterable, List, Tuple
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_BOOK_ID_RE = re.compile(r"/(?:book|chapter)/(\d+)")
_PAGE_SIZE = 40
_STATUS_WORD = {0: "連載中", 1: "完結済"}
_ADULT_MARKERS = ("性描写", "成人", "R18", "18禁")
_SEARCH_BODY: Dict[str, Any] = {
    "user_label": {"query_conditions": []},
    "book_status": {},
    "word_count": {},
    "day_since_last_update": {},
    "publish_date": {},
    "exclude_labels": [],
    "sort_index": None,
    "publication": "ALL",
    "sign_status": {},
    "vip_status": {},
}


def _status_of(book: Dict[str, Any]) -> str:
    finish = book.get("finish_status")
    if finish == 1 or book.get("finished") == 1:
        return "Completed"
    if finish == 0:
        return "Ongoing"
    return "Unknown"


def _is_adult(book: Dict[str, Any]) -> bool:
    for item in book.get("sensitives") or []:
        desc = str(item.get("desc") or "") if isinstance(item, dict) else ""
        if any(marker in desc for marker in _ADULT_MARKERS):
            return True
    for label in book.get("labels") or []:
        name = str(label.get("label_name") or "") if isinstance(label, dict) else ""
        if any(marker in name for marker in _ADULT_MARKERS):
            return True
    return False


class NeopageCrawler(SoupTemplate):
    base_url = ["https://neopage.com/"]
    language = "ja"
    can_search = True
    request_rate_limit = 1

    # -- catalogue (search) -------------------------------------------- #

    def _search_page(self, query: str, page: int, size: int) -> List[Dict[str, Any]]:
        home = self.scraper.origin.rstrip("/") + "/"
        url = f"{home}v1/searching/search?page={page}&size={size}"
        if query:
            url += f"&query={quote(query)}"
        body = dict(_SEARCH_BODY)
        resp = self.scraper.post(url, json=body).json()
        data = resp.get("data") if isinstance(resp, dict) else None
        items = data.get("list") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        return [b for b in items if isinstance(b, dict) and b.get("book_id")]

    def _result(self, book: Dict[str, Any]) -> SearchResult:
        info_bits = [
            str(book["author"]["author_name"]).strip()
            if isinstance(book.get("author"), dict) and book["author"].get("author_name")
            else "",
            f"{book['total_chapter']} chapters" if book.get("total_chapter") else "",
            _STATUS_WORD.get(book.get("finish_status") or 0, ""),
        ]
        cover = None
        home = self.scraper.origin.rstrip("/") + "/"
        cover_image = book.get("book_cover_image") or {}
        if isinstance(cover_image, dict) and cover_image.get("cover_image"):
            cover = self.absolute_url(str(cover_image["cover_image"]))
        return SearchResult(
            title=str(book.get("name") or "").strip(),
            url=f"{home}book/{book['book_id']}",
            info=" · ".join(b for b in info_bits if b),
            cover=cover,
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        books = self._search_page(query, 1, _PAGE_SIZE)
        return [self._result(b) for b in books][:50]

    # -- novel info ----------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        match = _BOOK_ID_RE.search(novel.url or "")
        if not match:
            raise LNException(f"No book id in novel URL: {novel.url}")
        book_id = match.group(1)
        home = self.scraper.origin.rstrip("/") + "/"
        data = self.scraper.get_json(f"{home}v1/book/info/{book_id}/0?check_pay=1")
        book = data.get("data") if isinstance(data, dict) else None
        if not isinstance(book, dict) or not book.get("name"):
            raise LNException(f"Book not found: {novel.url}")

        novel.title = str(book["name"]).strip()
        author = book.get("author") or {}
        novel.author = (
            str(author["author_name"]).strip()
            if isinstance(author, dict) and author.get("author_name")
            else ""
        )
        cover_image = book.get("book_cover_image") or {}
        novel.cover_url = (
            self.absolute_url(str(cover_image["cover_image"]))
            if isinstance(cover_image, dict) and cover_image.get("cover_image")
            else ""
        )
        novel.synopsis = str(book.get("intro") or "").strip()
        novel.alternative_titles = [
            str(t).strip()
            for t in (book.get("inner_title"), book.get("sub_title"))
            if t and str(t).strip() != novel.title
        ]
        genres: List[str] = []
        for key in ("category", "sub_category"):
            cat = book.get(key) or {}
            if isinstance(cat, dict) and cat.get("category_name"):
                name = str(cat["category_name"]).strip()
                if name and name not in genres:
                    genres.append(name)
        novel.genres = genres
        novel.tags = [
            str(label["label_name"]).strip()
            for label in book.get("labels") or []
            if isinstance(label, dict) and label.get("label_name")
        ]
        novel.status = _status_of(book)
        novel.is_adult = _is_adult(book)

        groups = book.get("volume_list") or []
        if not isinstance(groups, list) or not groups:
            first = book.get("firstVolumeOrDefault") or {}
            groups = [first] if isinstance(first, dict) else []

        locked = 0
        seen_urls = set()
        for group in groups:
            if not isinstance(group, dict):
                continue
            free: List[Tuple[str, str]] = []
            for chapter in group.get("chapters") or []:
                if not isinstance(chapter, dict):
                    continue
                if chapter.get("vip_flag"):
                    locked += 1
                    continue
                cid = str(chapter.get("chapter_id") or "")
                if not cid or cid == "0" or cid in seen_urls:
                    continue
                seen_urls.add(cid)
                free.append((cid, str(chapter.get("name") or "").strip()))
            if not free:
                continue
            volume = Volume(id=len(novel.volumes) + 1, title=str(group.get("name") or "").strip())
            novel.volumes.append(volume)
            for cid, title in free:
                novel.chapters.append(
                    Chapter(
                        id=len(novel.chapters) + 1,
                        volume=volume.id,
                        url=f"{home}chapter/{book_id}/{cid}",
                        title=title,
                    )
                )
        if not novel.volumes:
            novel.volumes = [Volume(id=1)]
        if locked:
            logger.info(f"Skipped {locked} locked chapter(s) of {novel.url}")

    # -- chapter body (rendered) ---------------------------------------- #

    @staticmethod
    def _body_ready(container: PageSoup) -> bool:
        paras = [
            p
            for p in container.find_all("p")
            if "blank" not in str(p.get("class") or "").split() and p.text
        ]
        return len(paras) > 3 and len(container.get_text()) > 200

    @staticmethod
    def _prune_container(container: PageSoup) -> None:
        for bad in container.find_all(["script", "style", "iframe", "form", "button", "nav"]):
            bad.decompose()
        for p in container.find_all("p"):
            if "blank" in str(p.get("class") or "").split() or not p.text:
                p.decompose()

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.render_soup(
            chapter.url,
            wait_for="div.reading-content div.content.pay-0 p:nth-of-type(4)",
            timeout=30,
        )
        container = soup.select_one("div.reading-content div.content")
        if not container:
            raise LNException(f"Chapter body did not render: {chapter.url}")
        classes = str(container.get("class") or "").split()
        if "pay-1" in classes:
            raise LNException(f"Chapter is locked: {chapter.url}")
        if not self._body_ready(container):
            raise LNException(f"Chapter body did not render: {chapter.url}")
        self._prune_container(container)
        body = self.cleaner.extract_contents(container)
        if len(body.strip()) < 100:
            raise LNException(f"Chapter body empty after render: {chapter.url}")
        chapter.body = body
