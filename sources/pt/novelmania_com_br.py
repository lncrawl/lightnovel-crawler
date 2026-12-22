"""Novel Mania (pt-BR) — TanStack Start SPA backed by a public JSON API.

The site is client-rendered, but everything the crawler needs is served by the
same-origin API under ``/api`` (the native backend already sends the Origin /
Referer headers the API requires):

* ``/api/novels?q=<query>&items=<n>&page=<n>``          search
* ``/api/novels/<slug>``                                metadata
* ``/api/novels/<slug>/chapters?page=<n>&items=50``     chapter list (max 50/page)

Chapter bodies are server-rendered HTML on the reader page
``/novels/<slug>/capitulos/<chapter-slug>``.
"""

import logging
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_STATUS_MAP = {
    "ativo": NovelStatus.ongoing.value,
    "em andamento": NovelStatus.ongoing.value,
    "completo": NovelStatus.completed.value,
    "finalizado": NovelStatus.completed.value,
    "concluido": NovelStatus.completed.value,
    "parado": NovelStatus.hiatus.value,
    "hiato": NovelStatus.hiatus.value,
    "pausado": NovelStatus.hiatus.value,
}

# Site cross-promotion that the new code removes from chapter bodies.
_PROMO_TEXT = "Sabia que o autor também escreve"

_EDITIONS = {
    "light novel": "Light Novel",
    "web novel": "Web Novel",
    "raw": "Raw",
}


class NovelmaniaComBrCrawler(CrawlerTemplate):
    base_url = [
        "https://novelmania.com.br/",
        "https://www.novelmania.com.br/",
    ]
    language = "pt"
    has_manga = False
    has_mtl = False
    can_search = True

    # -- helpers ------------------------------------------------------- #

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _api(self, path: str, **params: Any) -> Any:
        query = "&".join(f"{k}={quote(str(v), safe='')}" for k, v in params.items())
        url = f"{self._home().rstrip('/')}{path}"
        if query:
            url += "?" + query
        return self.scraper.get_json(url)

    @staticmethod
    def _slug_from_url(url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if not parts:
            return ""
        if parts[0] == "novels" and len(parts) >= 2:
            return parts[1]
        return parts[-1]

    @staticmethod
    def _status(value: Optional[str]) -> str:
        return _STATUS_MAP.get((value or "").strip().lower(), NovelStatus.unknown.value)

    @staticmethod
    def _first(data: Dict[str, Any], *keys: str) -> Optional[str]:
        for key in keys:
            value = data.get(key)
            if value:
                return str(value)
        return None

    def _search_result(self, item: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(item.get("title") or "").strip(),
            url=f"{self._home()}novels/{item['slug']}",
            cover=self.absolute_url(
                self._first(item.get("cover") or {}, "original", "large", "small", "thumb") or ""
            ),
            info=" | ".join(
                str(x) for x in (item.get("author"), item.get("status"), item.get("kind")) if x
            ),
        )

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        data = self._api("/api/novels", q=query, items=24, page=1)
        return [self._search_result(item) for item in (data.get("data") or [])]

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = self._slug_from_url(novel.url)
        if not slug:
            raise LNException(f"Cannot determine novel slug from {novel.url!r}")

        data = (self._api(f"/api/novels/{quote(slug)}") or {}).get("data") or {}
        if not data:
            raise LNException(f"No metadata for novel {slug!r}")

        novel.title = (data.get("title") or "").strip()
        novel.author = (data.get("author") or "").strip()

        cover = data.get("cover") or {}
        novel.cover_url = self._first(cover, "original", "large", "small", "thumb") or ""

        synopsis = data.get("synopsis") or ""
        if synopsis:
            soup = self.scraper.make_soup(synopsis)
            novel.synopsis = self.cleaner.extract_contents(soup.body or soup)

        categories = [
            c.get("name", "").strip() for c in (data.get("categories") or []) if c.get("name")
        ]
        novel.genres = categories
        novel.tags = list(categories)
        kind = (data.get("kind") or "").strip()
        novel.edition = _EDITIONS.get(kind.lower(), "")

        novel.alternative_titles = [
            t.strip() for t in (data.get("alternativeTitles") or []) if t and t.strip()
        ]
        novel.status = self._status(data.get("status"))

        self._read_chapter_list(novel, slug)

    def _read_chapter_list(self, novel: Novel, slug: str) -> None:
        volume_ids: Dict[str, Any] = {}
        editors: List[str] = []
        translators: List[str] = []
        page = 1
        while True:
            data = self._api(f"/api/novels/{quote(slug)}/chapters", page=page, items=50)
            items = data.get("data") or []
            if not items:
                break
            for item in items:
                unity = item.get("unity") or {}
                unity_key = unity.get("id") or unity.get("name") or "default"
                if unity_key not in volume_ids:
                    vol_id = len(volume_ids) + 1
                    volume_ids[unity_key] = vol_id
                    name = unity.get("name") or unity.get("title") or f"Volume {vol_id}"
                    novel.add_volume(id=vol_id, title=name.strip())
                vol_id = volume_ids[unity_key]

                for person in item.get("translators") or []:
                    name = (person.get("username") or "").strip()
                    if name and name not in translators:
                        translators.append(name)
                for person in item.get("editors") or []:
                    name = (person.get("username") or "").strip()
                    if name and name not in editors:
                        editors.append(name)

                novel.add_chapter(
                    title=(item.get("title") or "").strip(),
                    url=f"{self._home()}novels/{slug}/capitulos/{item['slug']}",
                    volume=vol_id,
                )

            meta = data.get("meta") or {}
            if page >= (meta.get("pages") or page):
                break
            page += 1

        novel.editors = editors
        novel.translators = translators

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = soup.select_one("div.rich-text-content") or soup.select_one(
            "[class*=rich-text-content]"
        )
        if not body:
            chapter.body = ""
            return
        # Site cross-promotion at the end of chapters: "Sabia que o autor também
        # escreve outros gêneros?" followed by a link to another novel.
        for promo in body.find_all("p"):
            if _PROMO_TEXT not in promo.get_text():
                continue
            link_p = promo.next_sibling
            if (
                link_p
                and link_p.name == "p"
                and link_p.find("a", href=lambda h: h is not None and "/novels/" in h)
            ):
                link_p.decompose()
            promo.decompose()
        chapter.body = self.cleaner.extract_contents(body)
