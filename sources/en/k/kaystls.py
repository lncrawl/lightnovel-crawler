"""kaystls.site (Kay's translations) - English translations, WordPress.

- Catalog: ``/browse/`` cards via admin-ajax ``kay_browse_query`` (nonce from the grid),
  20 per page, about 82 series. Search: admin-ajax ``kay_series_search``.
- Chapter list: the series page embeds ``window.KaySeriesTOCData`` (all chapters, with
  titles). The hidden ``input.lockedChapters`` lists the locked chapter URLs; they are
  skipped and counted in the log. Locked chapters answer "This chapter is locked".
- Body: ``.entry-content`` of the chapter page; the Patreon/Ko-fi blocks are removed.
- Measured (per novel, locked share from the series page): frontier-magic-pharmacist
  86 percent free, going-to-another-world 95, fairyland-technology-overlord 94,
  reincarnated-in-the-mastermind 86. Others are 47 to 72 percent free.
- The REST ``kaystls-chapters/v1`` API answers 403 without credentials: not used.
"""

import json
import logging
import re
from typing import Any, Dict, List

from lncrawl.core import Chapter, Novel, NovelStatus, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}
_LOCKED_TEXT = "This chapter is locked"


def _toc_data(html: str) -> Dict[str, Any]:
    i = html.find("window.KaySeriesTOCData")
    if i < 0:
        return {}
    start = html.find("{", i)
    depth = 0
    for k in range(start, len(html)):
        if html[k] == "{":
            depth += 1
        elif html[k] == "}":
            depth -= 1
            if depth == 0:
                return json.loads(html[start : k + 1])
    return {}


class KaysTLCrawler(SoupTemplate):
    base_url = ["https://kaystls.site/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _ajax(self, data: Dict[str, Any]) -> Any:
        return self.scraper.post(
            f"{self._home()}wp-admin/admin-ajax.php",
            data=data,
            headers={"X-Requested-With": "XMLHttpRequest"},
        ).json()

    def search(self, query: str) -> List[SearchResult]:
        rows = self._ajax({"action": "kay_series_search", "q": query.strip()})
        if not isinstance(rows, list):
            return []
        return [
            SearchResult(title=r["title"], url=r["url"], cover=r.get("image") or None)
            for r in rows[:50]
            if isinstance(r, dict) and r.get("url")
        ]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        html = str(soup)
        toc = _toc_data(html)
        if not toc.get("chapters"):
            raise LNException(f"No chapter list on {novel.url}")

        title_tag = soup.select_one(".wp-block-columns h1")
        novel.title = title_tag.get_text(" ", strip=True) if title_tag else ""
        cover = soup.select_one(".wp-block-cover__image-background")
        if cover:
            novel.cover_url = image_url(self, cover, novel.url) or ""
        novel.status = _STATUS.get(str(toc.get("statusKey", "")), NovelStatus.unknown.value)

        h4 = soup.find(lambda t: t.name == "h4" and "Synopsis" in t.get_text())
        synopsis: List[str] = []
        if h4:
            p = h4.next_sibling
            while p:
                if p.name == "p":
                    if p.select_one("a[href]"):
                        break
                    synopsis.append(p.get_text(" ", strip=True))
                p = p.next_sibling
        novel.synopsis = "\n".join(s for s in synopsis if s)

        lock_input = soup.select_one("input.lockedChapters")
        locked = set(str(lock_input.get("value") or "").split(",")) if lock_input else set()
        locked.discard("")
        skipped = 0
        for ch in toc["chapters"]:
            if ch["href"] in locked:
                skipped += 1
                continue
            novel.add_chapter(
                url=self.absolute_url(str(ch["href"]), novel.url),
                title=ch.get("title", ""),
                volume=1,
            )
        logger.info(
            "%s: %d free chapters, %d locked skipped",
            novel.title,
            len(novel.chapters),
            skipped,
        )
        novel.add_volume(id=1, title="Volume 1")

    def download_chapter(self, chapter: Chapter) -> None:
        ec = self.scraper.get_soup(chapter.url).select_one(".entry-content")
        if not ec:
            raise LNException(f"No content at {chapter.url}")
        if _LOCKED_TEXT in ec.get_text(" ", strip=True):
            raise LNException(f"Locked chapter: {chapter.url}")
        for bad in ec.select(".donate, .ko-fi-button"):
            bad.decompose()
        for el in list(ec.find_all(True)):
            if (
                re.sub(r"[\s|]+", " ", el.get_text(" ", strip=True)).strip()
                == "Previous chapter TOC Next chapter"
            ):
                el.decompose()
        # Chapter 1 starts with a site banner (logo, tagline): drop what precedes the heading.
        key = re.split(r"[:：]", chapter.title or "")[0].strip()
        tags = ec.find_all(["p", "h1", "h2", "h3", "h4", "img"])
        hit = next(
            (
                i
                for i, el in enumerate(tags)
                if el.name != "img" and key and el.get_text(" ", strip=True).startswith(key)
            ),
            None,
        )
        for el in tags[:hit] if hit else []:
            el.decompose()
        chapter.body = self.cleaner.extract_contents(ec)
