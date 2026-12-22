"""CinderTL (cindertl.com): English translations, Next.js front end over a JSON API.

- Catalog: ``/api/novels`` returns every novel with its metadata (author, cover,
  synopsis HTML, comma-separated tags, status, chapter counts). Slug and id come
  from there; no HTML scraping.
- Chapter list: ``/api/chapters/published/<id>``. ``is_premium`` marks paywalled
  chapters; ``freed_at`` set means the chapter was released for free.
- Locked: chapters with ``is_premium`` and no ``freed_at`` are skipped and counted
  in the log. Discord-only bonus chapters (``/api/discord/bonus-novels``) are not in
  the published list; they are counted in the log and never fetched.
- Body: ``/api/chapters/content/<chapter id>``. A locked chapter answers with a
  500-character preview and ``locked: true``; raised as LNException, never
  returned as text. Credit and visit-site lines are watermarks and are stripped
  from bodies.
"""

import html
import logging
import re
from typing import Any, Dict, List
import unicodedata

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://www.cindertl.com"
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.cancelled.value,
}
_SEPARATOR = re.compile(r"^[-_*\s]{3,}$")
_INVISIBLE = re.compile("[\u00ad\u200b\u200e\u200f\u2060\ufeff]")
_LOOKALIKES = str.maketrans(
    {
        "\u0421": "C",
        "\u0441": "c",
        "\u0456": "i",
        "\u0435": "e",
        "\u043e": "o",
        "\u0440": "p",
        "\u0422": "T",
        "\u0430": "a",
        "\u0443": "y",
        "\u0445": "x",
        "\u0455": "s",
    }
)
# A watermark paragraph names the site AND carries a credit or visit cue, so prose such as
# "Cinder translations of the old scrolls..." is kept. "(End of the Chapter)" is removed
# wherever it appears (it can prefix a translator note in the same paragraph).
_WATERMARK = re.compile(r"cinder\s*(?:tl|translations?)\b", re.IGNORECASE)
_WATERMARK_CUE = re.compile(
    r"\b(?:visit\b|support\b|patreon|ko-?fi|translator\s*:|https?://|www\."
    r"|read(?:ing)?\s+(?:at|on)\b|read\s+the\s+(?:latest|newest)\b)"
    r"|cinder\s*tl\s*(?:\.|\(\s*dot\s*\)|\bdot\b)\s*com\b",
    re.IGNORECASE,
)
_END_MARK = re.compile(r"\(\s*end of (?:the )?chapter\s*\)\s*", re.IGNORECASE)


def _is_watermark(text: str) -> bool:
    folded = unicodedata.normalize("NFKC", _INVISIBLE.sub("", text)).translate(_LOOKALIKES)
    return (
        len(folded) <= 300
        and bool(_WATERMARK.search(folded))
        and bool(_WATERMARK_CUE.search(folded))
    )


def _slug_of(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1]


class CinderTLCrawler(CrawlerTemplate):
    base_url = ["https://www.cindertl.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    # ---- API helpers -------------------------------------------------

    def _novels(self) -> List[Dict[str, Any]]:
        data = self.scraper.get_json(f"{_SITE}/api/novels")
        novels = data.get("novels") if isinstance(data, dict) else None
        if not isinstance(novels, list) or not novels:
            raise LNException("Novel catalog missing from /api/novels")
        return novels

    def _search_result(self, n: Dict[str, Any]) -> SearchResult:
        info = f"{n.get('status') or 'unknown'} · {n.get('chapter_count') or 0} chapters"
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=f"{_SITE}/novel/{n['slug']}",
            info=info,
            cover=(
                self.absolute_url(str(n["cover_image"]), page_url=_SITE + "/")
                if n.get("cover_image")
                else ""
            ),
        )

    # ---- listings ----------------------------------------------------

    def search(self, query: str) -> List[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [
            n
            for n in self._novels()
            if q in (n.get("title") or "").lower() or q in (n.get("raw_title") or "").lower()
        ]
        return [self._search_result(n) for n in hits[:50]]

    # ---- novel page --------------------------------------------------

    def read_novel(self, novel: Novel) -> None:
        slug = _slug_of(novel.url)
        meta = next((n for n in self._novels() if n.get("slug") == slug), None)
        if meta is None:
            raise LNException(f"Novel not in catalog: {slug}")

        novel.title = (meta.get("title") or "").strip()
        novel.author = (meta.get("author_name") or "").strip()
        if meta.get("cover_image"):
            novel.cover_url = self.absolute_url(str(meta["cover_image"]), page_url=novel.url)
        novel.status = _STATUS.get((meta.get("status") or "").lower(), NovelStatus.unknown.value)

        raw_title = (meta.get("raw_title") or "").strip()
        novel.alternative_titles = [raw_title] if raw_title and raw_title != novel.title else []

        tags = [t.strip() for t in (meta.get("tags") or "").split(",") if t.strip()]
        synopsis = self._synopsis(meta.get("synopsis") or "")
        novel.tags = tags
        novel.synopsis = synopsis

        novel.add_volume(id=1)
        novel_id = meta["id"]
        rows = self.scraper.get_json(f"{_SITE}/api/chapters/published/{novel_id}")
        rows = rows.get("chapters") if isinstance(rows, dict) else None
        if not isinstance(rows, list):
            raise LNException(f"Chapter list missing for novel {novel_id}")

        locked = 0
        for row in sorted(rows, key=lambda r: r.get("chapter_number") or 0):
            if row.get("is_premium") and not row.get("freed_at"):
                locked += 1
                continue
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                url=f"{_SITE}/api/chapters/content/{row['id']}",
                title=(row.get("title") or "").strip(),
                volume=1,
            )

        bonus = self._discord_bonus_count(novel_id)
        logger.info(
            "%s: %d free chapters, skipped %d locked, %d Discord-only bonus chapters not fetched",
            slug,
            len(novel.chapters),
            locked,
            bonus,
        )

    def _discord_bonus_count(self, novel_id: int) -> int:
        try:
            data = self.scraper.get_json(f"{_SITE}/api/discord/bonus-novels")
            counts = data.get("counts") if isinstance(data, dict) else None
            return int((counts or {}).get(str(novel_id), 0) or 0)
        except Exception as e:  # informational only  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.debug("Discord bonus count unavailable: %s", e)
            return 0

    def _synopsis(self, raw: str) -> str:
        """Blurb as plain paragraphs; the site's 'Synopsis:' heading paragraph is dropped."""
        soup = self.scraper.make_soup(raw)
        paras = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        if not any(paras) and soup.get_text(strip=True):
            paras = [soup.get_text(" ", strip=True)]
        paras = [t for t in paras if t and t.lower() != "synopsis:"]
        return "\n".join(paras)

    # ---- body --------------------------------------------------------

    def download_chapter(self, chapter: Chapter) -> None:
        data = self.scraper.get_json(chapter.url)
        if not isinstance(data, dict):
            raise LNException(f"Unexpected chapter payload: {chapter.url}")
        if data.get("locked") or data.get("access") == "locked":
            # Live API: 500-character preview with locked=true; never used as text.
            raise LNException(f"Chapter is locked: {chapter.url}")
        content = str(data.get("content") or "")
        if not content.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        chapter.body = self._body_html(content)

    def _body_html(self, content: str) -> str:
        soup = self.scraper.make_soup(content)
        paras = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        if not any(paras):
            paras = [line.strip() for line in soup.get_text("\n").split("\n")]
        paras = [_END_MARK.sub("", _INVISIBLE.sub("", t)).strip() for t in paras]
        paras = [t for t in paras if t and not _SEPARATOR.match(t) and not _is_watermark(t)]
        return "".join(f"<p>{html.escape(t, quote=False)}</p>" for t in paras)
