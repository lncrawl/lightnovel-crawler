"""Novel Shaven (novelshaven.com): Vinext (Next.js) front end, per-novel paywall.

- Catalog: /series?page=N, 31 cards a page. Slug from the card link, title from the
  cover alt text ("<title> cover"). Paging stops when a page adds no new slug.
- Novel: /series/<slug>. The server payload (``.rsc.push("...")`` chunks) holds the
  series object and every chapter (``chapter_num``, ``is_premium``, ``is_padding``).
- Locked: ``is_premium`` chapters are skipped and counted. ``is_padding`` placeholders
  ("Padded chapter ...") are skipped too.
- Body: chapter page, one ``div#paragraph-N`` per paragraph.
"""

import html
import json
import logging
import re
from typing import Any, Dict, List, Union

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://novelshaven.com"
_MAX_CATALOG_PAGES = 20
_RESERVED = {"ranking"}
# Leading run of bracketed tags written into the synopsis, e.g. "[No Romance] Chen Zhou ..."
_LEAD_TAGS = re.compile(r"^\s*((?:\[[^\[\]\n.!?]{1,40}\]\s*)+)")
_CHAPTER_START = re.compile(r'\{"id":"[0-9a-f-]{36}","title":')
_SERIES_START = re.compile(r'\{"id":"[0-9a-f-]{36}","slug":"%s"')
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}

_RSC_PUSH_ANY = re.compile(
    r'(?:self\.__next_f\.push\(\[\d+,|\.rsc\.push\()"((?:\\.|[^"\\])*)"(?:\]\)|\))'
)
_RSC_ROW_ID = re.compile(rb"([0-9a-fA-F]+):")


def _balanced_end(text: str, start: int) -> int:
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                return index + 1
    return -1


def _rsc_payload(html: str) -> str:
    parts: List[str] = []
    for raw in _RSC_PUSH_ANY.findall(html):
        try:
            parts.append(json.loads(f'"{raw}"'))
        except ValueError:
            continue
    return "".join(parts)


def _rsc_objects(payload: str, start: "re.Pattern[str]") -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    for match in start.finditer(payload):
        end = _balanced_end(payload, match.start())
        if end < 0:
            continue
        try:
            obj = json.loads(payload[match.start() : end])
        except ValueError:
            continue
        if isinstance(obj, dict):
            found.append(obj)
    return found


def _rsc_rows(raw: Union[bytes, str]) -> Dict[str, Union[str, bytes]]:
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    rows: Dict[str, Union[str, bytes]] = {}
    pos = 0
    while pos < len(data):
        if data[pos : pos + 1] == b"\n":
            pos += 1
            continue
        if data[pos : pos + 1] == b":":
            end = data.find(b"\n", pos)
            pos = len(data) if end < 0 else end + 1
            continue
        match = _RSC_ROW_ID.match(data, pos)
        if not match:
            break
        row_id = match.group(1).decode("ascii")
        start = match.end()
        if data[start : start + 1] == b"T":
            comma = data.find(b",", start + 1)
            if comma < 0:
                break
            try:
                size = int(data[start + 1 : comma], 16)
            except ValueError:
                break
            start = comma + 1
            rows[row_id] = data[start : start + size].decode("utf-8", "replace")
            pos = start + size
            continue
        end = data.find(b"\n", start)
        if end < 0:
            end = len(data)
        rows[row_id] = data[start:end]
        pos = end + 1
    return rows


def _num(value: Any) -> str:
    value = float(value)
    return str(int(value)) if value.is_integer() else str(value)


class NovelShavenCrawler(CrawlerTemplate):
    base_url = ["https://novelshaven.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    # ---- catalog -----------------------------------------------------

    def _cards(self, page: int) -> List[SearchResult]:
        text = self.scraper.get(f"{_SITE}/series?page={page}").text
        out: List[SearchResult] = []
        for m in re.finditer(r'href="/series/([a-z0-9-]+)"', text):
            slug = m.group(1)
            if slug in _RESERVED:
                continue
            window = text[m.end() : m.end() + 1500]
            alt = re.search(r'alt="([^"]+?) cover"', window)
            cover = re.search(r'src="(https://cdn\.novelshaven\.com/series-covers/[^"]+)"', window)
            out.append(
                SearchResult(
                    title=html.unescape(alt.group(1)).strip() if alt else slug.replace("-", " "),
                    url=f"{_SITE}/series/{slug}",
                    info="",
                    cover=html.unescape(cover.group(1)) if cover else None,
                )
            )
        return out

    def _catalog(self, limit: int = 0) -> List[SearchResult]:
        seen: Dict[str, SearchResult] = {}
        for page in range(1, _MAX_CATALOG_PAGES + 1):
            fresh = [r for r in self._cards(page) if r.url not in seen]
            if not fresh:
                break
            for r in fresh:
                seen[r.url] = r
            if limit and len(seen) >= limit:
                break
        return list(seen.values())

    def search(self, query: str) -> List[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [r for r in self._catalog() if q in r.title.lower()]
        return hits[:50]

    # ---- novel page --------------------------------------------------

    def read_novel(self, novel: Novel) -> None:
        slug = novel.url.rstrip("/").rsplit("/", 1)[-1]
        page = self.scraper.get(f"{_SITE}/series/{slug}").text
        payload = _rsc_payload(page)
        series = _rsc_objects(payload, re.compile(_SERIES_START.pattern % re.escape(slug)))
        if not series:
            raise LNException(f"Series payload not found: {slug}")
        s = series[0]

        novel.title = (s.get("title") or "").strip()
        novel.author = (s.get("author") or "").strip()
        novel.cover_url = s.get("optimized_cover_url") or s.get("cover_url") or ""
        # A "$N" synopsis points at row N of the payload (a text row).
        synopsis = s.get("synopsis") or ""
        if isinstance(synopsis, str) and re.fullmatch(r"\$[0-9a-f]+", synopsis):
            text = _rsc_rows(payload).get(synopsis[1:], "")
            synopsis = text if isinstance(text, str) else ""
        synopsis = synopsis.strip()
        if s.get("original_title"):
            novel.alternative_titles = [str(s["original_title"]).strip()]
        novel.status = _STATUS.get((s.get("status") or "").lower(), NovelStatus.unknown.value)
        tags = [
            t["tags"]["name"].strip()
            for t in s.get("series_tags") or []
            if t.get("tags", {}).get("name")
        ] + [
            g["genres"]["name"].strip()
            for g in s.get("series_genres") or []
            if g.get("genres", {}).get("name")
        ]
        # the site writes some tags as a bracketed line at the top of the synopsis
        lead = _LEAD_TAGS.match(synopsis)
        if lead:
            for tag in re.findall(r"\[([^\[\]\n]+)\]", lead.group(1)):
                tag = tag.strip()
                if tag and tag not in tags:
                    tags.append(tag)
            synopsis = synopsis[lead.end() :].strip()
        novel.tags = tags
        novel.synopsis = synopsis

        rating = (s.get("content_rating") or "").upper()
        novel.is_adult = rating not in ("", "SAFE")
        novel.volumes = []
        novel.chapters = []
        novel.add_volume(id=1)

        rows: List[Any] = []
        seen = set()
        for c in _rsc_objects(payload, _CHAPTER_START):
            if "chapter_num" not in c or c.get("id") in seen:
                continue
            seen.add(c["id"])
            rows.append(c)
        rows.sort(key=lambda c: float(c["chapter_num"]))

        padding = premium = 0
        for c in rows:
            if c.get("is_padding"):
                padding += 1
                continue
            if c.get("is_premium"):
                premium += 1
                continue
            num = _num(c["chapter_num"])
            novel.add_chapter(
                url=f"{novel.url.rstrip('/')}/chapter-{num}",
                title=(c.get("title") or "").strip(),
                volume=1,
            )
        logger.info(
            "%s: %d free chapters, skipped %d locked and %d padding placeholders",
            slug,
            len(novel.chapters),
            premium,
            padding,
        )

    # ---- body --------------------------------------------------------

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        paras = [p.get_text(" ", strip=True) for p in soup.select('div[id^="paragraph-"]')]
        chapter.body = "".join(f"<p>{html.escape(t, quote=False)}</p>" for t in paras if t)
