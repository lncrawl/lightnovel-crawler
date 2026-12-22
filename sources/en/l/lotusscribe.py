"""lotusscribe.com — Next.js pages router (``__NEXT_DATA__``), human translations.

Routes (all server-rendered, no API):

* ``GET /``                            homepage: ``pageProps.novelInfo`` lists the
                                       novels, used for browse and search
* ``GET /novel/<slug>/``               novel metadata, translator and the chapter
                                       list (``novel_content``, a JSON string);
                                       chapter URLs are anchors on the page
* ``GET /novel/<slug>/<n>-<chapter>/`` chapter body in ``novel_content.content``

Paid chapters are skipped. Chapters whose ``published_time`` is still in the
future are skipped too: they have no body yet. Search is a local filter over the
homepage list, since no search route was found on the site.
"""

from datetime import datetime, timezone
from html import escape
import json
import logging
import re
from typing import Any, Dict, List, Tuple
from urllib.parse import quote

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    SearchResult,
    SoupTemplate,
    parse_status,
)

logger = logging.getLogger(__name__)

_SEARCH_LIMIT = 20
_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)
_NOVEL_SLUG = re.compile(r"/novel/([^/?#]+)")


def _as_json(value: Any) -> Any:
    """Several pageProps values are JSON strings rather than objects."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _truthy(value: Any) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes")


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _is_future(value: Any, now: datetime) -> bool:
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when > now


def _unique(values: Any) -> List[str]:
    out: List[str] = []
    for value in values:
        value = (value or "").strip()
        if value and value not in out:
            out.append(value)
    return out


class LotusScribeCrawler(SoupTemplate):
    base_url = ["https://lotusscribe.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _novel_slug(self, url: str = "") -> str:
        match = _NOVEL_SLUG.search(url)
        return match.group(1) if match else ""

    def _fetch(self, url: str) -> Tuple[str, Dict[str, Any]]:
        """HTML text and the ``pageProps`` from ``__NEXT_DATA__``."""
        html = self.scraper.get(url).text
        match = _NEXT_DATA.search(html)
        props: Dict[str, Any] = {}
        if match:
            try:
                data = json.loads(match.group(1))
                props = (data.get("props") or {}).get("pageProps") or {}
            except ValueError:
                props = {}
        return html, props

    def _catalog(self) -> List[Dict[str, Any]]:
        _, props = self._fetch(self._home())
        rows: List[Dict[str, Any]] = []
        seen = set()
        for item in props.get("novelInfo") or []:
            slug = item.get("novel_title_slug")
            if not slug or slug in seen:
                continue
            seen.add(slug)
            rows.append(item)
        return rows

    def _result(self, item: Dict[str, Any]) -> SearchResult:
        slug = item["novel_title_slug"]
        image = item.get("image_path")
        author = (item.get("author") or "").strip()
        return SearchResult(
            title=(item.get("novel_title") or "").strip(),
            url=f"{self._home()}novel/{quote(slug)}/",
            info=author,
            cover=self.absolute_url(image, self._home()) if image else None,
        )

    def _html_paragraphs(self, raw: str) -> str:
        soup = self.scraper.make_soup(raw or "")
        parts = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        if not parts:
            parts = [soup.get_text(" ", strip=True)]
        return "\n".join(part for part in parts if part)

    # -- Crawler API --------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        needle = (query or "").strip().lower()
        if not needle:
            return []
        results: List[SearchResult] = []
        for item in self._catalog():
            haystack = " ".join(
                str(item.get(key) or "")
                for key in ("novel_title", "novel_title_original", "author")
            ).lower()
            if needle in haystack:
                results.append(self._result(item))
                if len(results) >= _SEARCH_LIMIT:
                    break
        return results

    def read_novel(self, novel: Novel) -> None:
        slug = self._novel_slug(novel.url)
        if not slug:
            raise ValueError(f"Cannot determine novel slug from {novel.url!r}")
        url = f"{self._home()}novel/{quote(slug)}/"
        html, props = self._fetch(url)
        soup = self.scraper.make_soup(html)
        novel_data = props.get("novel") or {}

        novel.title = (novel_data.get("novel_title") or "").strip()
        novel.author = (novel_data.get("author") or "").strip()
        original = (novel_data.get("novel_title_original") or "").strip()
        novel.alternative_titles = [original] if original and original != novel.title else []

        translator = props.get("novel_translator") or {}
        name = (
            (translator.get("translator_name") or "").strip()
            if isinstance(translator, dict)
            else ""
        )
        novel.translators = [name] if name else []

        genres = _unique(str(novel_data.get("genre") or "").split(","))
        tags = _unique(str(novel_data.get("tags") or "").split(","))
        novel.genres = genres
        novel.tags = tags

        image = novel_data.get("image_path")
        novel.cover_url = self.absolute_url(image, url) if image else ""
        novel.synopsis = self._html_paragraphs(novel_data.get("synopsis") or "")

        status_tag = soup.select_one(".nd-status")
        key = status_tag.get_text(strip=True).lower() if status_tag else ""
        novel.status = parse_status(key) or NovelStatus.unknown.value

        links: Dict[int, str] = {}
        for anchor in soup.select(f'a[href*="/novel/{slug}/"]'):
            href = anchor.get("href") or ""
            match = re.search(rf"/novel/{re.escape(slug)}/(\d+)-", str(href))
            if match:
                links.setdefault(int(match.group(1)), self.absolute_url(str(href), url))

        rows = _as_json(props.get("novel_content")) or []
        if not isinstance(rows, list):
            rows = []

        now = datetime.now(timezone.utc)
        paid = future = unlinked = 0
        novel.add_volume(id=1, title="Volume 1")
        for row in sorted(rows, key=lambda r: _int(r.get("chapter_no"))):
            number = _int(row.get("chapter_no"))
            if _truthy(row.get("paid")):
                paid += 1
                continue
            if _is_future(row.get("published_time"), now):
                future += 1
                continue
            chapter_url = links.get(number)
            if not chapter_url:
                unlinked += 1
                continue
            novel.add_chapter(
                title=(row.get("chapter_title") or "").strip(),
                url=chapter_url,
                volume=1,
            )
        logger.info(
            "%s: %d free chapters, %d paid, %d not yet published, %d without link",
            novel.title,
            len(novel.chapters),
            paid,
            future,
            unlinked,
        )
        if not novel.chapters:
            logger.warning("No free chapters found for %s", url)

    def download_chapter(self, chapter: Chapter) -> None:
        _, props = self._fetch(chapter.url)
        content = _as_json(props.get("novel_content"))
        if not isinstance(content, dict) or _truthy(content.get("paid")):
            chapter.body = ""
            return
        soup = self.scraper.make_soup(content.get("content") or "")
        parts = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        if not parts:
            parts = [soup.get_text("\n", strip=True)]
        chapter.body = "\n".join(f"<p>{escape(part)}</p>" for part in parts if part)
