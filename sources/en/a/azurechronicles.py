"""Azure Chronicles (azurechronicles.com).

WordPress with the azurechronicles plugin. Paywall is per novel and per chapter:
some novels are fully free, others are partly or fully coin-locked. Each chapter
in the plugin's chapter list carries ``access_reason`` (``free`` or
``login_required``) and ``is_released``; only free, released chapters are kept and
the rest are skipped and counted.

- catalog / novel info: ``/wp-json/azurechronicles/v2/novels`` (sort=views) and
  ``/wp-json/azurechronicles/v2/novels/<id>`` (cover, status, genres, tags);
- search / permalinks: ``/wp-json/wp/v2/ac_novel`` (search, include=ids);
- chapters: ``/wp-json/azurechronicles/v2/novels/<id>/chapters`` (100 per page);
- bodies: ``/wp-json/wp/v2/ac_chapter/<id>`` ``content.rendered``.
"""

import ast
from html import unescape
import logging
import re
from typing import Any, Dict, List, Tuple
from urllib.parse import quote_plus, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_V2 = "wp-json/azurechronicles/v2/"
_WP = "wp-json/wp/v2/"
_PAGE_CAP = 10
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


def _as_list(value: Any) -> List[str]:
    if isinstance(value, list):
        return [str(x) for x in value]
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            return [str(x) for x in ast.literal_eval(value)]
        except (ValueError, SyntaxError):
            return []
    return []


class AzureChroniclesCrawler(CrawlerTemplate):
    base_url = ["https://azurechronicles.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    # -- helpers ------------------------------------------------------- #

    def _permalinks(self, ids: List[int], post_type: str = "ac_novel") -> Dict[int, str]:
        out: Dict[int, str] = {}
        for i in range(0, len(ids), 100):
            batch = ",".join(str(x) for x in ids[i : i + 100])
            data = self.scraper.get_json(
                f"{self._home}{_WP}{post_type}?include={batch}&per_page=100&_fields=id,link"
            )
            for row in data or []:
                if row.get("link"):
                    out[int(row["id"])] = row["link"]
        return out

    # -- listings ------------------------------------------------------ #

    def search(self, query: str) -> List[SearchResult]:
        data = self.scraper.get_json(
            f"{self._home}{_WP}ac_novel?search={quote_plus(query)}&per_page=50&_fields=id,link,title"
        )
        out: List[SearchResult] = []
        for row in data or []:
            if not row.get("link"):
                continue
            out.append(
                SearchResult(
                    title=unescape((row.get("title") or {}).get("rendered", "")).strip(),
                    url=row["link"],
                    info="",
                )
            )
        return out[:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = urlparse(novel.url).path.rstrip("/").split("/")[-1]
        wp = self.scraper.get_json(
            f"{self._home}{_WP}ac_novel?slug={quote_plus(slug)}&_fields=id,link,content,title"
        )
        if not wp:
            raise LNException(f"No novel found for {novel.url}")
        nid = int(wp[0]["id"])

        info = ((self.scraper.get_json(f"{self._home}{_V2}novels/{nid}") or {}).get("data")) or {}
        novel.title = unescape(info.get("title") or "").strip()
        novel.cover_url = str(info.get("cover_url") or "")
        novel.tags = []
        for raw in _as_list(info.get("genres")) + _as_list(info.get("tags")):
            tag = raw.lstrip("#").strip()
            if tag and tag not in novel.tags:
                novel.tags.append(tag)
        novel.status = _STATUS.get(str(info.get("status", "")).lower(), NovelStatus.unknown.value)
        if info.get("title_ar"):
            novel.alternative_titles = [unescape(str(info["title_ar"])).strip()]
        novel.author = str(info.get("author") or "").strip()
        team = str(info.get("team") or "").strip()
        novel.translators = [team] if team else []

        desc = str(info.get("description") or "").strip()
        if not desc:
            html = (wp[0].get("content") or {}).get("rendered", "")
            soup = self.scraper.make_soup(html).body if html else None
            desc = (
                "\n".join(p.get_text(" ", strip=True) for p in soup.find_all("p")) if soup else ""
            )
        paras = [re.sub(r"\s+", " ", x).strip() for x in desc.split("\n")]
        novel.synopsis = "\n".join(x for x in paras if x)

        # Chapter list, free and released only.
        free: List[Any] = []
        skipped = 0
        total_pages = 1
        page = 1
        while page <= _PAGE_CAP:
            data = self.scraper.get_json(
                f"{self._home}{_V2}novels/{nid}/chapters?per_page=100&page={page}"
            )
            block = (data or {}).get("data") or {}
            items = block.get("items") or []
            total_pages = (block.get("meta") or {}).get("total_pages", 1)
            for c in items:
                if (
                    c.get("has_access")
                    and c.get("access_reason") == "free"
                    and c.get("is_released", True)
                ):
                    free.append(c)
                else:
                    skipped += 1
            if page >= total_pages or not items:
                break
            page += 1

        def order(c: Any) -> Tuple[Any, ...]:
            try:
                return (0, float(c.get("chapter_number")), 0)
            except (TypeError, ValueError):
                return (1, 0.0, str(c.get("created_at", "")))

        free.sort(key=order)
        links = self._permalinks([int(c["id"]) for c in free], post_type="ac_chapter")
        novel.add_volume(id=1)
        for c in free:
            cid = int(c["id"])
            if cid not in links:
                skipped += 1
                continue
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                title=unescape(c.get("title") or "").strip(),
                url=links[cid],
                volume=1,
                post_id=cid,
            )
        if skipped:
            logger.info("Skipped %d locked chapter(s) of %s", skipped, novel.url)

    def download_chapter(self, chapter: Chapter) -> None:
        post_id = chapter.get("post_id")
        if not post_id:
            raise LNException(f"No post id for {chapter.url}")
        data = self.scraper.get_json(f"{self._home}{_WP}ac_chapter/{post_id}?_fields=content")
        html = ((data or {}).get("content") or {}).get("rendered") or ""
        body = self.scraper.make_soup(html).body
        if not body or not body.get_text(strip=True):
            raise LNException(f"Empty body for {chapter.url}")
        for tag in body.select("script, style, iframe, form, .ac-you-may-like__card"):
            tag.decompose()
        # The body opens with its own "Chapter N: title" line; the downloader adds
        # the chapter heading, so drop the duplicate.
        first = body.find("p")
        if first and re.match(
            r"^\s*Chapter\s+[\d.]+", first.get_text(" ", strip=True), re.IGNORECASE
        ):
            first.decompose()
        chapter.body = self.cleaner.extract_contents(body)
