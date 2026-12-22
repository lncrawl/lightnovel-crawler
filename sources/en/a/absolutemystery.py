"""AbsoluteMystery (absolutemystery.com): Nuxt SSR site of translated novels.

- Catalog: /api/platform/novels returns every novel in one unpaged JSON list. No site
  search: search filters that list on the name.
- Novel: /series/<slug> is server rendered. Its __NUXT_DATA__ payload (devalue format)
  holds the chapter list under data["novel-<slug>"]["chapters"].
- Chapters with isLocked / no access (coin-locked, placeholders) are skipped and counted.
- Bodies: the chapter page's payload carries pinia.series.chapterContent.content (HTML).
- The site shows no author, genre or translator per novel; those fields stay empty.
"""

from html import escape
import json
import logging
import re
from typing import Any, Dict, Iterable, List, Set

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://absolutemystery.com"
_NUXT_DATA = re.compile(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}

_REACTIVE = {"Reactive", "ShallowReactive", "Ref", "ShallowRef"}
_DEVALUE_TAGS = {
    "Reactive",
    "ShallowReactive",
    "Ref",
    "EmptyRef",
    "Date",
    "Set",
    "Map",
    "BigInt",
}


def devalue_loads(flat: List[Any]) -> Any:
    """Decode a devalue flat array into its root value. None for an empty array."""
    if not flat:
        return None
    memo: Dict[int, Any] = {}
    bad: Set[int] = set()

    def revive(value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, int):
            return value
        if value < 0:
            return None
        if value >= len(flat):
            bad.add(value)
            return None
        if value in memo:
            return memo[value]
        item = flat[value]
        if isinstance(item, dict):
            out: Dict[str, Any] = {}
            memo[value] = out
            for key, child in item.items():
                out[key] = revive(child)
            return out
        if isinstance(item, list):
            head = item[0] if item else None
            if isinstance(head, str) and head in _REACTIVE:
                memo[value] = None  # guards a cycle through the wrapper
                inner = revive(item[1]) if len(item) == 2 else None
                memo[value] = inner
                return inner
            if isinstance(head, str) and head in _DEVALUE_TAGS:
                memo[value] = None
                return None
            out_list: List[Any] = []
            memo[value] = out_list
            for child in item:
                out_list.append(revive(child))
            return out_list
        memo[value] = item
        return item

    result = revive(0)
    if bad:
        logger.warning(
            "devalue: %d distinct index(es) past the end of a %d-item array (max %d)",
            len(bad),
            len(flat),
            max(bad),
        )
    return result


def _nuxt_payload(html: str) -> Dict[str, Any]:
    """Hydrated __NUXT_DATA__ of a page. Values are flat-indexed (devalue): each
    object or list holds indexes into the flat array, negative indexes are null."""
    match = _NUXT_DATA.search(html)
    if not match:
        raise LNException("Nuxt payload not found")
    return devalue_loads(json.loads(match.group(1)))


class AbsoluteMysteryCrawler(CrawlerTemplate):
    base_url = ["https://absolutemystery.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _catalog(self) -> List[Dict[str, Any]]:
        novels = self.scraper.get_json(f"{_SITE}/api/platform/novels") or []
        return [n for n in novels if n.get("slug") and n.get("chaptersCount")]

    def _result(self, n: Dict[str, Any]) -> SearchResult:
        info = f"{n.get('status') or 'unknown'}, {n['chaptersCount']} chapters"
        return SearchResult(
            title=(n.get("name") or "").strip(),
            url=f"{_SITE}/series/{n['slug']}",
            info=info,
            cover=(
                self.absolute_url(n["imageUrl"], page_url=f"{_SITE}/") if n.get("imageUrl") else ""
            ),
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        return [self._result(n) for n in self._catalog() if q in (n.get("name") or "").lower()]

    def read_novel(self, novel: Novel) -> None:
        slug = novel.url.rstrip("/").rsplit("/", 1)[-1]
        page = _nuxt_payload(self.scraper.get(novel.url).text)
        data = page.get("data") or {}
        entry = data.get(f"novel-{slug}") or {}
        info = entry.get("novel")
        if not info:
            raise LNException(f"Novel not found: {slug}")

        novel.title = (info.get("name") or "").strip()
        if info.get("imageUrl"):
            novel.cover_url = self.absolute_url(info["imageUrl"], page_url=novel.url)
        novel.synopsis = self.cleaner.extract_contents(
            self.scraper.make_soup(info.get("description") or "").body
        )
        novel.status = _STATUS.get(str(info.get("status") or "").lower(), NovelStatus.unknown.value)

        keep: List[Dict[str, Any]] = []
        locked = 0
        for c in entry.get("chapters") or []:
            if c.get("isLocked") or not c.get("hasAccess") or c.get("isPlaceholder"):
                locked += 1
            else:
                keep.append(c)
        keep.sort(key=lambda c: c.get("sequence") or 0)
        for c in keep:
            novel.add_chapter(
                url=f"{_SITE}/series/{slug}/chapter/{c['slug']}",
                title=(c.get("name") or "").strip(),
            )
        if locked:
            logger.info("%s: skipped %d locked chapter(s)", slug, locked)

    def download_chapter(self, chapter: Chapter) -> None:
        page = _nuxt_payload(self.scraper.get(chapter.url).text)
        content = ((page.get("pinia") or {}).get("series") or {}).get("chapterContent") or {}
        if content.get("isLocked") or not content.get("content"):
            raise LNException(f"Chapter is locked: {chapter.url}")
        body = str(content["content"])
        if "<p" not in body:
            # some chapters are stored as plain text with line breaks
            body = "".join(f"<p>{escape(line)}</p>" for line in body.splitlines() if line.strip())
        chapter.body = body
