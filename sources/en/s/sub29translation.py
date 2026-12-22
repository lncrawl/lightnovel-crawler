"""Sub29 Translation (sub29translation.com) — WordPress CPTs ``novel`` and ``chapter``.

- Catalog, search and novel record: ``/wp-json/wp/v2/novel`` (title, synopsis in
  ``content``, cover from the embedded featured media, ``genre`` and
  ``novel_status`` terms). Chapter bodies: ``/wp-json/wp/v2/chapter/<id>``
  (``content.rendered``); a ``content.protected`` record is locked.
- Chapter list: the theme AJAX action ``sub29_get_novel`` (and ``sub29_get_novel_chapters``),
  which the chapter REST records do not expose (no novel link in REST). The actions
  need the ``sub29Data`` nonce the theme localizes for every anonymous visitor on
  the home page; it is scraped fresh per instance, never stored.
- The AJAX ``translator`` field is the original author (the theme prints it as
  "Author: ..."); ``jpTitle`` is the original Japanese/Korean title.
- Measured 2026-12-15: 18 novels in the catalog. Paywall probe on 4 novels
  (flowerpotman 31 chapters, saintprincess, ttguy completed, refgod): every
  sampled chapter, first and last included, is a public record with a full free
  body — no locked chapters found.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Iterable
from urllib.parse import quote_plus, urlencode

from bs4 import BeautifulSoup

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_PLACEHOLDER_RE = re.compile(r"placeholder|default|no-?image", re.IGNORECASE)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_CATALOG_MAX_PAGES = 2


class Sub29TranslationCrawler(CrawlerTemplate):
    can_search = True
    base_url = ["https://sub29translation.com/"]
    language = "en"

    def initialize(self) -> None:
        self._term_cache: dict[str, dict[Any, str]] = {}
        self._nonce: str | None = None

    @property
    def api(self) -> str:
        return f"{self.base_url[0]}wp-json/wp/v2/"

    @property
    def ajax_url(self) -> str:
        return f"{self.base_url[0]}wp-admin/admin-ajax.php"

    # -- taxonomy helpers ---------------------------------------------- #

    def _terms(self, taxonomy: str) -> dict[Any, str]:
        if taxonomy not in self._term_cache:
            data = self.scraper.get_json(f"{self.api}{taxonomy}?per_page=100&_fields=id,name")
            self._term_cache[taxonomy] = (
                {t["id"]: unescape(t.get("name", "")).strip() for t in data if isinstance(t, dict)}
                if isinstance(data, list)
                else {}
            )
        return self._term_cache[taxonomy]

    def _names_of(self, taxonomy: str, ids: Any) -> list[str]:
        names = self._terms(taxonomy)
        return [names[i] for i in ids or [] if i in names]

    # -- catalog ------------------------------------------------------- #

    @staticmethod
    def _embedded_cover(rec: dict[str, Any]) -> str | None:
        try:
            url = rec["_embedded"]["wp:featuredmedia"][0]["source_url"]
        except (KeyError, IndexError, TypeError):
            return None
        return None if _PLACEHOLDER_RE.search(url) else url

    def _result(self, rec: dict[str, Any]) -> SearchResult:
        status = self._names_of("novel_status", rec.get("novel_status"))
        return SearchResult(
            title=unescape(rec.get("title", {}).get("rendered", "")).strip(),
            url=rec["link"],
            info=status[0] if status else "",
            cover=self._embedded_cover(rec),
        )

    def _catalog(self, query: str, pages: int) -> list[SearchResult]:
        out: list[SearchResult] = []
        for page in range(1, pages + 1):
            data = self.scraper.get_json(
                f"{self.api}novel?per_page=100&page={page}&_embed=wp:featuredmedia{query}"
            )
            if not isinstance(data, list) or not data:
                break
            out += [self._result(rec) for rec in data if isinstance(rec, dict)]
            if len(data) < 100:
                break
        return out

    def search(self, query: str) -> Iterable[SearchResult]:
        if not query.strip():
            return []
        return self._catalog(f"&search={quote_plus(query)}", 1)[:50]

    def _get_nonce(self) -> str:
        nonce = self._nonce
        if nonce is None:
            soup = self.scraper.get_soup(self.base_url[0])
            scripts = "".join(s.get_text() for s in soup.find_all("script") if s.get_text())
            m = re.search(r'"nonce"\s*:\s*"([^"]+)"', scripts)
            if not m:
                raise LNException("No sub29Data nonce on the home page")
            nonce = m.group(1)
            self._nonce = nonce
        return nonce

    def _ajax(self, action: str, **params: Any) -> Any:
        data = self.scraper.get_json(
            f"{self.ajax_url}?{urlencode({'action': action, 'nonce': self._get_nonce(), **params})}"
        )
        if not isinstance(data, dict) or not data.get("success"):
            raise LNException(f"AJAX action {action} failed: {str(data)[:200]}")
        return data.get("data")

    # -- novel --------------------------------------------------------- #

    @staticmethod
    def _text_of(html: str) -> str:
        soup = BeautifulSoup(html or "", "html.parser")
        paras = [p.get_text(" ", strip=True) for p in soup.select("p")]
        return str("\n".join(x for x in paras if x) or soup.get_text(" ", strip=True))

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        slug = self._novel_url.rstrip("/").split("/")[-1]
        recs = self.scraper.get_json(
            f"{self.api}novel?slug={quote_plus(slug)}&_embed=wp:featuredmedia"
        )
        if not isinstance(recs, list) or not recs:
            raise LNException(f"No novel record for {self._novel_url}")
        rec = recs[0]

        self._novel.title = unescape(rec.get("title", {}).get("rendered", "")).strip()
        self._novel.synopsis = self._text_of(rec.get("content", {}).get("rendered", ""))
        self._novel.cover_url = self._embedded_cover(rec) or ""
        self._novel.genres = self._names_of("genre", rec.get("genre"))
        status_names = self._names_of("novel_status", rec.get("novel_status"))
        self._novel.status = _STATUS.get(
            status_names[0].strip().lower() if status_names else "",
            NovelStatus.unknown,
        )

        # Author, original title, tags and the chapter list live only in the
        # theme AJAX record; REST exposes none of them.
        data = self._ajax("sub29_get_novel", novel_id=rec["id"])
        if not isinstance(data, dict):
            raise LNException(f"No AJAX novel record for {self._novel_url}")
        self._novel.author = str(data.get("translator") or "").strip()
        jp_title = str(data.get("jpTitle") or "").strip()
        if jp_title and jp_title != self._novel.title:
            self._novel.alternative_titles = [jp_title]
        if data.get("genres"):
            self._novel.genres = [str(g).strip() for g in data["genres"]]
        self._novel.tags = [str(t).strip() for t in data.get("tags") or [] if str(t).strip()]
        ajax_status = str(data.get("status") or "").strip().lower()
        if ajax_status in _STATUS:
            self._novel.status = _STATUS[ajax_status]

        self._novel.volumes = [Volume(id=1)]
        seen: set[str] = set()
        for ch in data.get("chapters") or []:
            url = str(ch.get("url") or "")
            if not url or url in seen:
                continue
            seen.add(url)
            chapter = Chapter(
                id=len(self._novel.chapters) + 1,
                url=url,
                title=unescape(str(ch.get("title") or "")).strip(),
                volume=1,
            )
            chapter.extra = {"chapter_id": ch.get("id")}
            self._novel.chapters.append(chapter)

        if not self._novel.chapters:
            raise LNException(f"No chapters available for {self._novel_url}")

    # -- body ---------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        chapter_id = (getattr(chapter, "extra", None) or {}).get("chapter_id")
        if chapter_id:
            rec = self.scraper.get_json(
                f"{self.api}chapter/{quote_plus(str(chapter_id))}?_fields=id,content"
            )
        else:
            slug = chapter.url.rstrip("/").split("/")[-1]
            recs = self.scraper.get_json(
                f"{self.api}chapter?slug={quote_plus(slug)}&_fields=id,content"
            )
            rec = recs[0] if isinstance(recs, list) and recs else None
        if not isinstance(rec, dict):
            raise LNException(f"No chapter record at {chapter.url}")
        content = rec.get("content") or {}
        if content.get("protected"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        html = content.get("rendered", "")
        if not html.strip():
            raise LNException(f"Empty chapter body at {chapter.url}")
        soup = self.scraper.make_soup(html)
        body = soup.body or soup
        return self.cleaner.extract_contents(body)
