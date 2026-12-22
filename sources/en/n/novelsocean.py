"""Novelsocean (novelsocean.com): Next.js front end, per-chapter locks.

- Catalog: ``/api/novels?page=N&limit=100`` (JSON: ``novels``, ``total``). Search
  filters that list locally.
- Novel: title, author, cover, synopsis, genres and status come from the catalog entry.
  The novel page is fetched only to find the build's route chunk.
- Chapters: the page's server action ``getChaptersByNovelSlug(slug, page, 70)``, POSTed
  to ``/novel/<slug>`` with a ``Next-Action`` header. The action id changes on every
  build, so it is read from the route chunk each session.
- Locked chapters (``isLocked``) are skipped and counted in the log.
- Body: the chapter page's ``content`` reference points to a ``T<hex length>,<html>``
  row of the flight payload.
"""

import html as htmllib
import json
import logging
import re
from typing import Any, Dict, List, Optional, Union

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://novelsocean.com"
_PAGE_SIZE = 100
_MAX_CATALOG_PAGES = 10
_CHAPTERS_PER_PAGE = 70
_CHUNK = re.compile(r"static/chunks/app/novel/%5Bslug%5D/page-[0-9a-f]+\.js")
_ACTION = re.compile(r'"([0-9a-f]{40,})"[^"]{0,80}"getChaptersByNovelSlug"')
_CONTENT = re.compile(r'"content":"\$([0-9a-z]+)"')
_LEAD_HEADING = re.compile(r"^\s*<h[1-6][^>]*>(.*?)</h[1-6]\s*>", re.DOTALL | re.IGNORECASE)
_LEAD_BOLD = re.compile(r"^\s*<(strong|b)>(.*?)</\1>(.*)$", re.DOTALL | re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")
# A line break inside a word before a possessive ("Leon\n's") is a site wrap, not a space.
_SPLIT_POSSESSIVE = re.compile(r"(\w)\s*\n\s*(?=['’]\w)")
_STATUS = {
    "ONGOING": "Ongoing",
    "COMPLETED": "Completed",
    "HIATUS": "Hiatus",
}

_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[\d+,"((?:\\.|[^"\\])*)"\]\)')
_RSC_ROW_ID = re.compile(rb"([0-9a-fA-F]+):")


def _rsc_payload(html: str) -> str:
    parts: List[str] = []
    for raw in _RSC_PUSH.findall(html):
        try:
            parts.append(json.loads(f'"{raw}"'))
        except ValueError:
            continue
    return "".join(parts)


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


def _plain(fragment: str) -> str:
    text = htmllib.unescape(_TAG.sub("", fragment))
    return " ".join(text.split()).casefold()


def _strip_leading_title(body: str, title: str) -> str:
    """Drop a heading at the top of the body that only repeats the chapter title.

    The site puts the title in an <h2> as ``<strong>Title</strong>First sentence``.
    The title is removed; any text after it is kept as a paragraph. A heading whose
    text is not the title is left alone.
    """
    want = _plain(title)
    if not want:
        return body
    m = _LEAD_HEADING.match(body)
    if not m:
        return body
    content = m.group(1)
    bold = _LEAD_BOLD.match(content)
    if bold:
        lead, rest = bold.group(2), bold.group(3)
    else:
        lead, rest = content, ""
    if _plain(lead) != want:
        return body
    tail = body[m.end() :]
    if not rest.strip():
        return tail
    return f"<p>{rest.strip()}</p>" + tail


class NovelsOceanCrawler(CrawlerTemplate):
    base_url = ["https://novelsocean.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    _novels: Optional[List[Dict[str, Any]]] = None
    _action: Optional[str] = None

    def initialize(self) -> None:
        self._novels = None
        self._action = None

    # ---- catalog -----------------------------------------------------

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._novels is None:
            out: List[Dict[str, Any]] = []
            seen = set()
            for page in range(1, _MAX_CATALOG_PAGES + 1):
                data = self.scraper.get_json(
                    f"{_SITE}/api/novels?page={page}&limit={_PAGE_SIZE}&sortBy=createdAt-desc"
                )
                rows = [n for n in data.get("novels") or [] if n.get("slug") not in seen]
                if not rows:
                    break
                for n in rows:
                    seen.add(n["slug"])
                out += rows
                if len(rows) < _PAGE_SIZE:
                    break
            self._novels = out
        return self._novels

    def _result(self, n: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(n.get("title") or n["slug"]).strip(),
            url=f"{_SITE}/novel/{n['slug']}",
            info=(n.get("author") or ""),
            cover=n.get("coverImage") or None,
        )

    def search(self, query: str) -> List[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [n for n in self._catalog() if q in (n.get("title") or "").lower()]
        return [self._result(n) for n in hits[:50]]

    # ---- novel page --------------------------------------------------

    def _action_id(self, slug: str) -> str:
        if self._action is None:
            page = self.scraper.get(f"{_SITE}/novel/{slug}").text
            chunk = _CHUNK.search(page)
            if not chunk:
                raise LNException("Novel route chunk not found")
            js = self.scraper.get(f"{_SITE}/_next/{chunk.group(0)}").text
            action = _ACTION.search(js)
            if not action:
                raise LNException("getChaptersByNovelSlug action id not found")
            self._action = action.group(1)
        return self._action or ""

    def _chapter_rows(self, slug: str, action: str) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        page, pages = 1, 1
        while page <= pages:
            payload = json.dumps([slug, page, _CHAPTERS_PER_PAGE])
            text = self.scraper.post(
                f"{_SITE}/novel/{slug}",
                data=payload,
                headers={
                    "Next-Action": action,
                    "Accept": "text/x-component",
                    "Content-Type": "text/plain;charset=UTF-8",
                    "Origin": _SITE,
                },
            ).text
            row = _rsc_rows(text).get("1")
            if not isinstance(row, bytes) or not row.startswith(b"{"):
                raise LNException(f"Chapter list action returned no payload: {slug}")
            data = json.loads(row)
            rows += data.get("chapters") or []
            pages = int(data.get("totalPages") or 1)
            page += 1
        return rows

    def read_novel(self, novel: Novel) -> None:
        slug = novel.url.rstrip("/").rsplit("/", 1)[-1]
        entry = next((n for n in self._catalog() if n.get("slug") == slug), None)
        if entry is None:
            raise LNException(f"Novel not in catalog: {slug}")

        novel.title = (entry.get("title") or slug).strip()
        novel.author = (entry.get("author") or "").strip()
        novel.cover_url = entry.get("coverImage") or ""
        novel.synopsis = _SPLIT_POSSESSIVE.sub(r"\1", (entry.get("summary") or "").strip())
        tags = [g.strip() for g in entry.get("genres") or [] if g and g.strip()]
        novel.tags = tags
        novel.status = _STATUS.get(str(entry.get("status") or "").upper(), "Unknown")
        novel.is_adult = "18+" in tags
        novel.volumes = []
        novel.chapters = []
        novel.add_volume(id=1)

        rows: Dict[float, Dict[str, Any]] = {}
        for r in self._chapter_rows(slug, self._action_id(slug)):
            rows.setdefault(float(r["number"]), r)

        locked = 0
        base = novel.url.rstrip("/")
        for number in sorted(rows):
            r = rows[number]
            if r.get("isLocked"):
                locked += 1
                continue
            novel.add_chapter(
                url=f"{base}/chapter/{_num(number)}",
                title=(r.get("title") or "").strip(),
                volume=1,
            )
        logger.info("%s: %d free chapters, skipped %d locked", slug, len(novel.chapters), locked)

    # ---- body --------------------------------------------------------

    def download_chapter(self, chapter: Chapter) -> None:
        payload = _rsc_payload(self.scraper.get(chapter.url).text)
        ref = _CONTENT.search(payload)
        if not ref:
            raise LNException(f"Chapter content reference not found: {chapter.url}")
        body = _rsc_rows(payload).get(ref.group(1))
        if not isinstance(body, str):
            raise LNException(f"Chapter content row not found: {chapter.url}")
        chapter.body = _strip_leading_title(body, chapter.title or "")
