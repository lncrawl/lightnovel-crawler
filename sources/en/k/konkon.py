import base64
import json
import logging
import re
from typing import Any, Callable, Dict, Iterable, List, Optional

from lncrawl.core import Chapter, Novel, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://konkon.ink"
_API = "https://api-k.konkon.ink"
_NUXT_DATA = re.compile(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)
_CHAPTER_ID = re.compile(r"/read/chapter/(\d+)")
_EMPTY_P = re.compile(r"<p\b[^>]*>(?:\s|&nbsp;|<br\s*/?>|</?span[^>]*>)*</p>", re.IGNORECASE)
_STATUS = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "hiatus": "Hiatus",
}
_ADULT_TAGS = {"r18", "rated 18", "adult"}
_MAX_SEARCH_PAGES = 5  # 5 x 10 = MAX_RESULTS_PER_SOURCE (50)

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


def _devalue_loads(flat: List[Any]) -> Any:
    """Decode a devalue flat array into its root value."""
    if not flat:
        return None
    memo: Dict[int, Any] = {}
    bad: set = set()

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
                memo[value] = None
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


def _nuxt_payload(html: str) -> Any:
    match = _NUXT_DATA.search(html)
    if not match:
        raise LNException("Nuxt payload not found")
    return _devalue_loads(json.loads(match.group(1)))


def _find_dicts(
    node: Any, pred: Callable[[Dict[str, Any]], bool], acc: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    if isinstance(node, dict):
        if pred(node):
            acc.append(node)
        for v in node.values():
            _find_dicts(v, pred, acc)
    elif isinstance(node, list):
        for v in node:
            _find_dicts(v, pred, acc)
    return acc


def _cover_url(key: Optional[str]) -> Optional[str]:
    if not key:
        return None
    token = base64.b64encode(key.encode("utf-8")).decode("ascii")
    return f"{_API}/api/media/k/{token}"


def _names(items: Any) -> List[str]:
    out: List[str] = []
    for item in items or []:
        if isinstance(item, dict) and item.get("name"):
            out.append(str(item["name"]).strip())
    return out


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


class KonkonCrawler(Crawler):
    base_url = [
        "https://konkon.ink/",
        "https://api-k.konkon.ink/",
    ]
    language = "en"
    request_rate_limit = 1
    can_search = True

    def initialize(self) -> None:
        self._catalog_cache: Optional[List[Dict[str, Any]]] = None

    def _api(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        return self.scraper.get_json(f"{_API}{path}", params=params)

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._catalog_cache is None:
            data = self._api("/api/public/novels", params={"limit": 80}) or {}
            items = data.get("data") if isinstance(data, dict) else data
            items = items if isinstance(items, list) else []
            self._catalog_cache = [n for n in items if isinstance(n, dict) and n.get("slug")]
        return self._catalog_cache

    def _result(self, n: Dict[str, Any]) -> SearchResult:
        info = ", ".join(_names(n.get("genres"))[:4])
        cover = _cover_url(n.get("featured_image_thumb_medium_key") or n.get("featured_image_key"))
        return SearchResult(
            title=str(n.get("title") or "").strip(),
            url=f"{_SITE}/read/{n['slug']}",
            info=info,
            cover=cover or "",
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        q = query.strip()
        if not q:
            return []
        results: List[SearchResult] = []
        for page in range(1, _MAX_SEARCH_PAGES + 1):
            data = self._api("/api/public/search", params={"q": q, "page": page}) or {}
            items = data.get("results") or [] if isinstance(data, dict) else []
            if not isinstance(items, list):
                items = []
            for n in items:
                if isinstance(n, dict) and n.get("slug"):
                    results.append(self._result(n))
            meta = data.get("meta") or {} if isinstance(data, dict) else {}
            if not isinstance(meta, dict):
                meta = {}
            if not items or page >= _as_int(meta.get("last_page")):
                break
        return results

    def read_novel(self, novel: Novel) -> None:
        html = self.scraper.get(novel.url).text
        page = _nuxt_payload(html)
        novels = _find_dicts(page, lambda d: "novel_status" in d and "slug" in d, [])
        if not novels:
            raise LNException(f"Novel not found: {novel.url}")
        record = novels[0]

        novel.title = str(record.get("title") or "").strip()
        novel.author = str(record.get("author_name") or "").strip()
        novel.cover_url = _cover_url(record.get("featured_image_key")) or ""
        description = str(record.get("description") or "")
        if description:
            soup = self.scraper.make_soup(description)
            novel.synopsis = self.cleaner.extract_contents(soup.body or soup)
        novel.tags = _names(record.get("genres")) + _names(record.get("tags"))
        if any(t.lower() in _ADULT_TAGS for t in novel.tags):
            novel.is_adult = True
        novel.status = _STATUS.get(str(record.get("novel_status") or ""), "Unknown")

        volumes = _find_dicts(
            record.get("volumes") or [],
            lambda d: "chapters" in d and "order" in d,
            [],
        )
        volumes.sort(key=lambda v: _as_int(v.get("order")))

        locked = 0
        for vol in volumes:
            vol_title = str(vol.get("title") or "").strip()
            ch_list = [c for c in (vol.get("chapters") or []) if isinstance(c, dict)]
            ch_list.sort(key=lambda c: _as_int(c.get("sort_order")))
            free = []
            for c in ch_list:
                if c.get("is_locked") is True or not c.get("id"):
                    locked += 1
                    continue
                free.append(c)
            if not free:
                continue
            volume = novel.add_volume(title=vol_title)
            for c in free:
                url = f"{_SITE}/read/chapter/{c['id']}/{c.get('slug') or ''}"
                novel.add_chapter(
                    url=url,
                    title=str(c.get("title") or "").strip(),
                    volume=volume.id,
                )
        if locked:
            logger.info("%s: skipped %d locked/scheduled chapter(s)", novel.url, locked)

    def download_chapter(self, chapter: Chapter) -> None:
        m = _CHAPTER_ID.search(chapter.url or "")
        if not m:
            raise LNException(f"No chapter id in {chapter.url}")
        resp = self._api(f"/api/public/chapters/{m.group(1)}") or {}
        data = resp.get("data") if isinstance(resp, dict) else None
        data = data if isinstance(data, dict) else {}
        if data.get("is_locked") is True or not data.get("content"):
            raise LNException(f"Chapter is locked: {chapter.url}")
        chapter.body = _EMPTY_P.sub("", str(data["content"]))

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
