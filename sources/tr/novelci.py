"""Novelci (novelci.com) - Turkish web/light-novel platform (originals + translations).

The Next.js frontend reads everything from a public Supabase/PostgREST backend:

* ``romanlar``   one row per novel (title, synopsis, cover, genres, status, ...)
* ``bolumler``   one row per chapter, including the chapter text (``icerik``)
* ``profiller``  author / translator / editor display names

Chapter pages are ``/novel/<slug>/bolum-<n>``.
"""

import html as html_lib
import logging
import re
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlencode

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

# Public (publishable) anon key embedded in the site's own client bundle.
_SUPABASE_URL = "https://jafjjnlswiluuehzguqc.supabase.co/rest/v1"
_SUPABASE_KEY = "sb_publishable__8r5Kl8CPHmdgLuAWVQ4Qw_4XD5ADov"

_STATUSES = {
    "devam ediyor": NovelStatus.ongoing.value,
    "güncel": NovelStatus.ongoing.value,
    "tamamlandı": NovelStatus.completed.value,
    "tamamlandi": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "bırakıldı": NovelStatus.hiatus.value,
    "birakildi": NovelStatus.hiatus.value,
}


class NovelciCrawler(CrawlerTemplate):
    base_url = [
        "https://novelci.com/",
        "https://www.novelci.com/",
    ]
    language = "tr"
    has_manga = False
    has_mtl = False
    can_search = True

    def initialize(self) -> None:
        self._nc_id: Optional[int] = None
        self.scraper.headers["apikey"] = _SUPABASE_KEY
        self.scraper.headers["Authorization"] = f"Bearer {_SUPABASE_KEY}"

    # -- helpers ------------------------------------------------------- #

    def _rest(self, table: str, params: Dict[str, str]) -> Any:
        url = f"{_SUPABASE_URL}/{table}?{urlencode(params)}"
        return self.scraper.get_json(url)

    def _select_all(
        self, table: str, params: Dict[str, str], page_size: int = 1000
    ) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        while True:
            page = dict(params, limit=str(page_size), offset=str(len(rows)))
            chunk = self._rest(table, page) or []
            rows.extend(chunk)
            if len(chunk) < page_size:
                return rows

    @staticmethod
    def _slug(url: str) -> str:
        match = re.search(r"/novel/([^/?#]+)", url or "")
        return match.group(1) if match else ""

    def _search_result(self, item: Dict[str, Any]) -> SearchResult:
        info = " | ".join(str(x) for x in (item.get("durum"), item.get("tip")) if x)
        cover = str(item.get("resim_url") or "")
        return SearchResult(
            title=(str(item.get("ad") or "")).strip(),
            url=f"{self.scraper.origin}novel/{item.get('slug')}",
            info=info,
            cover=self.absolute_url(cover) if cover else "",
        )

    def _novel_id(self) -> int:
        if self._nc_id:
            return self._nc_id
        slug = self._slug(self.novel_url)
        rows = self._rest("romanlar", {"select": "id", "slug": f"eq.{slug}", "limit": "1"})
        if not rows:
            raise LNException(f"No novel for slug {slug!r}")
        self._nc_id = int(rows[0]["id"])
        return self._nc_id

    @staticmethod
    def _content_html(text: str) -> str:
        text = text or ""
        if re.search(r"<(p|br|div|em|strong|i|b)[\s>/]", text, re.IGNORECASE):
            return text
        lines = [html_lib.escape(line.strip()) for line in text.splitlines() if line.strip()]
        return "".join(f"<p>{line}</p>" for line in lines)

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        rows = self._rest(
            "romanlar",
            {
                "select": "ad,slug,durum,tip,resim_url",
                "ad": f"ilike.*{query}*",
                "gizli": "eq.false",
                "limit": "10",
            },
        )
        return [self._search_result(item) for item in (rows or [])]

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        slug = self._slug(novel.url)
        rows = self._rest("romanlar", {"select": "*", "slug": f"eq.{slug}", "limit": "1"})
        if not rows:
            raise LNException(f"No novel for slug {slug!r}")
        data = rows[0]
        if data.get("id") is not None:
            self._nc_id = int(data["id"])

        novel.title = (str(data.get("ad") or "")).strip()
        novel.synopsis = (str(data.get("ozet") or "")).strip()
        cover = str(data.get("resim_url") or "")
        if cover:
            novel.cover_url = self.absolute_url(cover)
        novel.alternative_titles = [
            t.strip() for t in (data.get("ozgun_adlar") or []) if t and t.strip()
        ]
        novel.status = _STATUSES.get(
            (str(data.get("durum") or "")).strip().lower(),
            NovelStatus.unknown.value,
        )

        genres = [g.strip() for g in (data.get("turler") or []) if g and g.strip()]
        novel.genres = genres
        # "tip" is the source type (cevirme / orijinal), not a tag
        tag = str(data.get("tur") or "").strip()
        novel.tags = list(dict.fromkeys(genres + ([tag] if tag else [])))

        self._read_credits(data, novel)
        self._read_chapter_list(slug, data.get("id"), novel)

    def _read_credits(self, data: Dict[str, Any], novel: Novel) -> None:
        roles = {
            "yazar_id": "author",
            "cevirmen_id": "translator",
            "editor_id": "editor",
        }
        ids = {role: data.get(key) for key, role in roles.items() if data.get(key)}
        if not ids:
            return
        joined = ",".join(str(v) for v in ids.values() if v is not None)
        rows = self._rest("profiller", {"select": "id,kullanici_adi", "id": f"in.({joined})"})
        names = {
            r["id"]: (str(r.get("kullanici_adi") or "")).strip()
            for r in (rows or [])
            if r.get("id")
        }
        if ids.get("author"):
            novel.author = names.get(ids["author"], "")
        if ids.get("translator") and names.get(ids["translator"]):
            novel.translators = [names[ids["translator"]]]
        if ids.get("editor") and names.get(ids["editor"]):
            novel.editors = [names[ids["editor"]]]

    def _read_chapter_list(self, slug: str, novel_id: Any, novel: Novel) -> None:
        rows = self._select_all(
            "bolumler",
            {
                "select": "bolum_no,baslik",
                "roman_id": f"eq.{novel_id}",
                "order": "bolum_no.asc",
            },
        )
        for item in rows:
            number = item.get("bolum_no") or len(novel.chapters) + 1
            novel.add_chapter(
                title=(str(item.get("baslik") or f"Bölüm {number}")).strip(),
                url=f"{self.scraper.origin}novel/{slug}/bolum-{number}",
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        match = re.search(r"bolum-(\d+)/?$", chapter.url or "")
        number = int(match.group(1)) if match else chapter.id
        rows = self._rest(
            "bolumler",
            {
                "select": "icerik",
                "roman_id": f"eq.{self._novel_id()}",
                "bolum_no": f"eq.{number}",
                "limit": "1",
            },
        )
        if not rows:
            chapter.body = ""
            return
        chapter.body = self._content_html(str(rows[0].get("icerik") or ""))
