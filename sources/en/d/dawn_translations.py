"""dawn-translations.com (Dawn) — English human translations, SvelteKit.

Routes (GET, no login):
- Catalogue: ``/api/novels/catalog`` -> ``{"projects": [...]}``, one request for all novels.
- Novel details: ``/api/novels/details?slug=<slug>`` -> ``{"project": {...}, ...}``.
- Chapter list: ``/api/novels/chapters?projectId=<id>`` -> ``{"chapters": [...]}`` with
  ``index``, ``title``, ``free``.
- Chapter body: ``/novel/<slug>/<index>/__data.json``, a SvelteKit devalue payload.

Paywall per novel: each chapter has a ``free`` flag. Locked chapters are skipped
from the table of contents and counted in the log.
"""

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Set

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult

logger = logging.getLogger(__name__)

_GENERATED_TITLE = re.compile(r"^\d{4}\s+.*?\s*-\s*(?:Chapter\s*)?(\d+)\s*$", re.IGNORECASE)
_NOVEL_PREFIXED_TITLE = re.compile(r"^.+\s+Chapter\s*(\d+)\s*$", re.IGNORECASE)
_MD_HEADING = re.compile(r"^\s*(#{1,6})\s+")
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


def _devalue_chapter(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for node in payload.get("nodes") or []:
        if not isinstance(node, dict) or node.get("type") != "data":
            continue
        arr = node.get("data") or []
        root = devalue_loads(arr)
        if isinstance(root, dict) and isinstance(root.get("chapter"), dict):
            return root
    return None


class DawnTranslationsCrawler(CrawlerTemplate):
    base_url = ["https://dawn-translations.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: Optional[List[Dict[str, Any]]] = None

    def _url(self, path: str) -> str:
        return self.scraper.origin.rstrip("/") + path

    def _api(self, path: str) -> Any:
        return self.scraper.get_json(self._url(path))

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._catalog_cache is None:
            data = self._api("/api/novels/catalog")
            self._catalog_cache = [p for p in (data.get("projects") or []) if p.get("slug")]
        return self._catalog_cache

    @staticmethod
    def _novel_slug(novel_url: str) -> str:
        parts = [p for p in novel_url.split("?")[0].split("/") if p]
        if "novel" in parts and parts.index("novel") + 1 < len(parts):
            return parts[parts.index("novel") + 1]
        raise ValueError(f"No novel slug in {novel_url}")

    def _result(self, p: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=str(p.get("title") or "").strip(),
            url=self._url(f"/novel/{p['slug']}"),
            info=f"{p.get('chapters_translated') or 0} chapters",
            cover=p.get("cover") or "",
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        q = query.strip().lower()
        hits = [
            p
            for p in self._catalog()
            if q in (p.get("title") or "").lower() or q in (p.get("author") or "").lower()
        ]
        return [self._result(p) for p in hits]

    def read_novel(self, novel: Novel) -> None:
        slug = self._novel_slug(novel.url)
        details = self._api(f"/api/novels/details?slug={slug}").get("project") or {}
        project_id = details.get("id")
        if not project_id:
            raise ValueError(f"No project id for {slug}")
        entry = next((p for p in self._catalog() if p.get("slug") == slug), {})

        novel.title = (details.get("title") or entry.get("title") or "").strip()
        novel.author = (details.get("author") or entry.get("author") or "").strip()
        novel.cover_url = details.get("cover") or entry.get("cover") or ""
        novel.synopsis = (details.get("synopsis") or entry.get("synopsis") or "").strip()
        novel.tags = list(
            dict.fromkeys(
                t.strip()
                for t in (entry.get("genres") or []) + (entry.get("tags") or [])
                if t and t.strip()
            )
        )
        novel.status = "Completed" if details.get("completed") else "Ongoing"

        chapters = self._api(f"/api/novels/chapters?projectId={project_id}").get("chapters") or []
        ordered = sorted(chapters, key=lambda c: c.get("index") or 0)
        locked = 0
        seen = set()
        for c in ordered:
            if not c.get("free"):
                locked += 1
                continue
            index = c.get("index")
            url = self._url(f"/novel/{slug}/{index}")
            if index is None or url in seen:
                continue
            seen.add(url)
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=url,
                    title=self._chapter_title(c.get("title") or ""),
                )
            )
        if locked:
            logger.info("%s: skipped %d locked chapter(s)", slug, locked)

    @staticmethod
    def _chapter_title(raw: str) -> str:
        title = " ".join(raw.split())
        m = _GENERATED_TITLE.match(title) or _NOVEL_PREFIXED_TITLE.match(title)
        if m:
            return f"Chapter {int(m.group(1))}"
        return title

    def download_chapter(self, chapter: Chapter) -> None:
        payload = self.scraper.get_json(chapter.url.rstrip("/") + "/__data.json")
        obj = _devalue_chapter(payload)
        if not obj:
            raise ValueError(f"No chapter data: {chapter.url}")
        ch = obj["chapter"]
        if not ch.get("free"):
            raise ValueError(f"Locked chapter: {chapter.url}")
        html = ch.get("content") or ""
        if not html.strip():
            raise ValueError(f"Empty chapter body: {chapter.url}")
        soup = self.scraper.make_soup(html)
        for span in soup.select("span"):
            if span.tag:
                span.tag.name = "p"
            span.attrs = {}
        for p in list(soup.find_all("p")):
            if not p.tag:
                continue
            first = p.tag.find(string=True)
            m = _MD_HEADING.match(str(first)) if first is not None else None
            if not m:
                continue
            if len(m.group(1)) == 1:
                p.decompose()
            elif first is not None:
                first.replace_with(str(first)[m.end() :])
        chapter.body = self.cleaner.extract_contents(soup.body or soup)
