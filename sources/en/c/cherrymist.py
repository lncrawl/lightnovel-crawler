"""Cherrymist Cafe (cherrymist.cafe) — English translations of Korean web novels.

Route: the site's JSON API, natively over HTTP.
- catalogue / search: ``GET /api/series?q=<query>``.
- novel metadata: ``GET /api/series/<slug>``.
- chapter list: ``GET /api/chapters?series_id=<id>`` and ``/api/volumes?...``.
- chapter bodies: ``GET /api/chapters/<id>`` returns glyph-ciphered HTML that
  the chapter page's own JS reveals, so bodies are rendered with ``render_soup``.

Locked chapters: ``price_type == "locked"`` in the chapter list are skipped and
counted. The revealed DOM carries an anti-copy watermark, stripped from the
body; any remaining private-use character fails the chapter.
"""

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote_plus, urlparse

from lncrawl.core import (
    Chapter,
    Novel,
    PageSoup,
    SearchResult,
    SoupTemplate,
    Volume,
    parse_status,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_WATERMARK_RE = re.compile("[\ufe00-\ufe0f\u200b-\u200d\u2060\ufeff]")
_PUA_RE = re.compile("[\ue000-\uf8ff]")
_FCNT_RE = re.compile(r"\[/?fcnt(?:\s+[^\]]*)?\]")
_STATUS_FLAG_RE = re.compile(
    r"(?:completed|complete)(?:\s+unlocked)?|(?:.+\s)?unlocked", re.IGNORECASE
)
_ABBR_STOPWORDS = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "of",
    "in",
    "on",
    "at",
    "to",
    "for",
    "with",
    "by",
    "is",
    "are",
    "was",
    "were",
    "isnt",
    "arent",
    "wasnt",
    "werent",
    "dont",
    "cant",
}
_SUPPORT_LINE = "Help us keep the site running"
_STATUS = {"dropped": "Cancelled"}


def _clean_title(title: str, abbr: str = "") -> str:
    cleaned = title.strip()
    if abbr:
        cleaned = re.sub(
            rf"^{re.escape(abbr)}(?:\s*[|•:]\s*|\s+)"
            r"(?=(?:Chapter|Ch\.?|Prologue|Epilogue|Vol\.?)(?![A-Za-z]))",
            "",
            cleaned,
        )
    return cleaned.strip()


def _is_status_flag(tag: str) -> bool:
    return bool(_STATUS_FLAG_RE.fullmatch(tag.strip()))


def _strip_watermark(text: str) -> str:
    return _WATERMARK_RE.sub("", text)


def _slug_of(url: str) -> str:
    parts = [p for p in urlparse(url).path.split("/") if p]
    return parts[-1] if parts else ""


def _initials_abbr(text: str) -> str:
    parts = [p for p in re.split(r"[^a-z0-9]+", text.lower()) if p]
    if len(parts) == 1:
        only = parts[0]
        return only.upper() if only.isalpha() and 2 <= len(only) <= 10 else ""
    initials = "".join(p[0] for p in parts if p not in _ABBR_STOPWORDS)
    return initials.upper() if 2 <= len(initials) <= 10 else ""


def _abbr_from_chapter_slug(slug: str) -> str:
    parts = [p for p in slug.split("-") if p]
    for idx, part in enumerate(parts):
        if part in {"chapter", "ch", "vol", "prologue", "epilogue", "part"} and idx:
            joined = "".join(parts[:idx])
            return joined.upper() if joined.isalpha() and 2 <= len(joined) <= 10 else ""
    return ""


def _derive_series_abbr(slug: str, title: str, chapter_slugs: List[str]) -> str:
    for cslug in chapter_slugs:
        abbr = _abbr_from_chapter_slug(cslug)
        if abbr:
            return abbr
    return _initials_abbr(slug) or _initials_abbr(title)


class CherrymistCrawler(SoupTemplate):
    base_url = ["https://cherrymist.cafe/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._series_abbr = ""

    # -- catalogue (search) -------------------------------------------- #

    def _result(self, item: Dict[str, Any]) -> Optional[SearchResult]:
        slug = item.get("slug")
        if not slug:
            return None
        home = self.scraper.origin.rstrip("/") + "/"
        info_bits = [
            str(item["author_name"]).strip() if item.get("author_name") else "",
            f"{item['total_chapters']} chapters" if item.get("total_chapters") else "",
            str(item["story_status"]).capitalize() if item.get("story_status") else "",
        ]
        cover = item.get("cover_image_url")
        return SearchResult(
            title=str(item.get("title") or slug),
            url=f"{home}series/{slug}/",
            info=" · ".join(b for b in info_bits if b),
            cover=self.absolute_url(str(cover)) if cover else None,
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        home = self.scraper.origin.rstrip("/") + "/"
        data = self.scraper.get_json(f"{home}api/series?q={quote_plus(query)}")
        if not isinstance(data, list):
            return []
        results = [self._result(i) for i in data if isinstance(i, dict)]
        return [r for r in results if r is not None][:50]

    # -- novel info ----------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = _slug_of(novel.url)
        if not slug:
            raise LNException(f"No series slug in novel URL: {novel.url}")
        home = self.scraper.origin.rstrip("/") + "/"
        series = self.scraper.get_json(f"{home}api/series/{slug}")
        if not isinstance(series, dict) or not series.get("title"):
            raise LNException(f"Series not found: {novel.url}")

        novel.title = str(series["title"]).strip()
        author = series.get("author_name") or series.get("original_author")
        novel.author = str(author).strip() if author else ""
        cover = series.get("cover_image_url")
        novel.cover_url = self.absolute_url(str(cover)) if cover else ""
        novel.synopsis = self._synopsis(series)
        alt = series.get("alternative_title")
        novel.alternative_titles = (
            [str(alt).strip()] if alt and str(alt).strip() != novel.title else []
        )
        novel.genres = [str(g) for g in series.get("genres") or [] if g]
        novel.tags = [str(t) for t in series.get("tags") or [] if t and not _is_status_flag(str(t))]
        story_status = str(series.get("story_status") or "")
        novel.status = _STATUS.get(story_status.lower()) or parse_status(story_status) or "Unknown"
        novel.is_adult = str(series.get("age_rating") or "") == "18+" or any(
            t.lower() == "smut" for t in novel.tags
        )

        translators: List[str] = []
        translator = series.get("translator")
        if isinstance(translator, dict) and translator.get("name"):
            translators.append(str(translator["name"]))
        elif series.get("translator_name"):
            translators.append(str(series["translator_name"]))
        for contrib in series.get("contributors") or []:
            if isinstance(contrib, dict):
                name = contrib.get("name") or contrib.get("username")
                if name and str(name) not in translators:
                    translators.append(str(name))
        novel.translators = translators

        series_id = series.get("id")
        chapters_data = self.scraper.get_json(f"{home}api/chapters?series_id={series_id}")
        if not isinstance(chapters_data, list):
            raise LNException(f"Chapter list failed for {novel.url}")

        def _order(c: Dict[str, Any]) -> Tuple[int, int, int, int]:
            pos = c.get("story_position")
            seq = c.get("post_seq") or 0
            return (
                1 if pos is None else 0,
                int(pos or 0),
                int(seq),
                int(c.get("id") or 0),
            )

        ordered = sorted((c for c in chapters_data if isinstance(c, dict)), key=_order)

        volumes_data: List[Dict[str, Any]] = []
        if any(c.get("volume_id") is not None for c in ordered):
            raw = self.scraper.get_json(f"{home}api/volumes?series_id={series_id}")
            if isinstance(raw, list):
                volumes_data = [v for v in raw if isinstance(v, dict)]
                volumes_data.sort(key=lambda v: int(v.get("volume_number") or 0))

        locked = 0
        seen = set()
        included: List[Tuple[Dict[str, Any], Any]] = []
        for c in ordered:
            if c.get("price_type") == "locked" or c.get("has_access_password"):
                locked += 1
                continue
            cslug = c.get("slug")
            if not cslug or cslug in seen:
                continue
            seen.add(cslug)
            included.append((c, c.get("volume_id")))

        self._series_abbr = _derive_series_abbr(
            slug,
            novel.title,
            [str(c.get("slug") or "") for c, _vid in included],
        )

        volume_ids = {vid for _, vid in included if vid is not None}
        volume_seq: Dict[Any, int] = {}
        novel.volumes = []
        for vol in volumes_data:
            vid = vol.get("id")
            if vid in volume_ids:
                volume_seq[vid] = len(novel.volumes) + 1
                novel.volumes.append(
                    Volume(
                        id=len(novel.volumes) + 1,
                        title=str(vol.get("title") or "").strip(),
                    )
                )
        grouped = bool(volume_seq)
        if not grouped:
            novel.volumes = [Volume(id=1)]

        for c, vid in included:
            if vid in volume_seq:
                chapter_volume: Optional[int] = volume_seq[vid]
            elif grouped:
                chapter_volume = next(iter(volume_seq.values()))
            else:
                chapter_volume = 1
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    volume=chapter_volume,
                    url=f"{home}chapter/{c['slug']}/",
                    title=_clean_title(str(c.get("title") or ""), self._series_abbr),
                )
            )
        if locked:
            logger.info(f"Skipped {locked} locked chapter(s) of {novel.url}")

    def _synopsis(self, series: Dict[str, Any]) -> str:
        raw = str(series.get("synopsis") or "")
        lines: List[str] = []
        if raw.strip():
            with_breaks = re.sub(r"</p\s*>|<p\b[^>]*>", "\r\n\r\n", raw, flags=re.IGNORECASE)
            lines = [
                self.scraper.make_soup(part).text if "<" in part else part.strip()
                for part in re.split(r"\r?\n\s*\r?\n", with_breaks)
                if part.strip()
            ]
            lines = [line for line in lines if line]
        if not lines and series.get("short_synopsis"):
            lines = [str(series["short_synopsis"]).strip()]
        cleaned = [re.sub(r"\s+", " ", _FCNT_RE.sub("", line)).strip() for line in lines]
        return "\n".join(line for line in cleaned if line)

    # -- chapter body (rendered) ---------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.render_soup(
            chapter.url,
            wait_for="div.cm-reader-body div.rich-content p",
            timeout=30,
        )
        container = self._body_container(soup, chapter.url)
        if not self._body_ready(container):
            raise LNException(f"Chapter body did not reveal: {chapter.url}")

        if not getattr(self, "_series_abbr", ""):
            self._series_abbr = _abbr_from_chapter_slug(
                _slug_of(chapter.url)
            ) or _derive_series_abbr(_slug_of(self.novel_url), "", [])
        self._prune_container(container, chapter, self._series_abbr)
        body = _strip_watermark(self.cleaner.extract_contents(container))
        if _PUA_RE.search(body):
            raise LNException(f"Chapter body still ciphered: {chapter.url}")
        if len(body.strip()) < 100:
            raise LNException(f"Chapter body empty after reveal: {chapter.url}")
        chapter.body = body

    @staticmethod
    def _body_container(soup: PageSoup, chapter_url: str) -> PageSoup:
        scoped = soup.select_one("div.cm-reader-body div.rich-content")
        if scoped:
            return scoped
        candidates = [
            c
            for c in soup.select("div.rich-content")
            if c.find_all("p") and "text-muted-foreground" not in str(c.get("class") or "").split()
        ]
        if not candidates:
            raise LNException(f"No chapter body: {chapter_url}")
        return max(candidates, key=lambda c: len(c.find_all("p")))

    @staticmethod
    def _body_ready(container: PageSoup) -> bool:
        text = container.get_text()
        if _PUA_RE.search(text):
            return False
        return bool(_strip_watermark(text).strip())

    @staticmethod
    def _prune_container(container: PageSoup, chapter: Chapter, abbr: str = "") -> None:
        for p in container.find_all("p"):
            text = _strip_watermark(p.text).strip()
            if text.startswith(_SUPPORT_LINE):
                p.decompose()
        first_p = container.find("p")
        if first_p:
            first_text = _clean_title(_strip_watermark(first_p.text), abbr)
            if first_text and first_text.rstrip(".").lower() == _clean_title(
                chapter.title or "", abbr
            ).lower().rstrip("."):
                first_p.decompose()
