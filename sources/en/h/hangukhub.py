"""HangukHub (hangukhub.com): Korean web novels, English fan translations.

Next.js App Router (RSC):
- Catalog: /series, one page with every novel in the RSC "novels" array; there is
  no site search, so search filters this catalog locally.
- Novel page: /series/<slug>, the synopsis block (``div.prose`` under "Synopsis").
- Chapters: /series/<slug>/chapters?sortOrder=desc&page=N, 50 per page, RSC
  "chapters" array, newest first. Chapter URL = /series/<slug>/<chapter.slug>.
- Locked chapters: ``patreonGating.isEnabled`` with an unlock date still in the
  future (or none). Their page has no article ("available to patrons"). Skipped.
- Body: ``article.chapter-content .content-rendered``; the leading h3 repeating the
  novel title is dropped. Translator notes ("Translator: ...") are kept.
"""

from datetime import datetime, timezone
import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://hangukhub.com"
_MAX_CHAPTER_PAGES = 40
_STATUS = {
    "ONGOING": "Ongoing",
    "COMPLETED": "Completed",
    "HIATUS": "Hiatus",
}
_EDITIONS = {"WEB_NOVEL": "Web Novel", "LIGHT_NOVEL": "Light Novel"}
_TOTAL = re.compile(r'"totalCount":(\d+)')
_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[\d+,"((?:\\.|[^"\\])*)"\]\)')


def _rsc_payload(html: str) -> str:
    parts: List[str] = []
    for raw in _RSC_PUSH.findall(html):
        try:
            parts.append(json.loads(f'"{raw}"'))
        except ValueError:
            continue
    return "".join(parts)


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


def _rsc_value(payload: str, marker: str) -> Any:
    index = payload.find(marker)
    if index < 0:
        return None
    start = index + len(marker) - 1
    end = _balanced_end(payload, start)
    if end < 0:
        return None
    try:
        return json.loads(payload[start:end])
    except ValueError:
        return None


def _iso(value: Optional[str]) -> Optional[datetime]:
    # RSC dates are "$D2026-12-17T16:10:00.000Z"
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("$D", "").replace("Z", "+00:00"))
    except ValueError:
        return None


def _is_locked(chapter: Dict[str, Any], now: datetime) -> bool:
    gating = chapter.get("patreonGating")
    if not isinstance(gating, dict) or not gating.get("isEnabled"):
        return bool(chapter.get("isPremium"))
    unlock = _iso(gating.get("scheduledUnlockAt"))
    return unlock is None or unlock > now


class HangukHubCrawler(CrawlerTemplate):
    base_url = ["https://hangukhub.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    _novel_title: str = ""

    def _novels(self) -> List[Dict[str, Any]]:
        page = self.scraper.get(f"{_SITE}/series").text
        novels = _rsc_value(_rsc_payload(page), '"novels":[')
        if not isinstance(novels, list):
            raise LNException("Catalog payload not found on /series")
        return [n for n in novels if isinstance(n, dict) and n.get("slug")]

    @staticmethod
    def _result(novel: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(novel.get("title") or "").strip(),
            url=f"{_SITE}/series/{novel['slug']}",
            info=(novel.get("status") or "").title(),
            cover=novel.get("coverImage") or "",
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [
            n
            for n in self._novels()
            if q in (n.get("title") or "").lower()
            or any(q in t.lower() for t in n.get("alternativeTitles") or [])
            or q in (n.get("author") or "").lower()
        ]
        return [self._result(n) for n in hits[:50]]

    def read_novel(self, novel: Novel) -> None:
        slug = novel.url.rstrip("/").rsplit("/", 1)[-1]
        matches = [n for n in self._novels() if n.get("slug") == slug]
        if not matches:
            raise LNException(f"Novel not in catalog: {slug}")
        entry = matches[0]

        novel.title = (entry.get("title") or "").strip()
        novel.author = (entry.get("author") or "").strip()
        novel.cover_url = entry.get("coverImage") or ""
        novel.alternative_titles = [
            t.strip() for t in entry.get("alternativeTitles") or [] if t and t.strip()
        ]
        novel.status = _STATUS.get(entry.get("status") or "", "Unknown")
        novel.edition = _EDITIONS.get(entry.get("type") or "", "")
        novel.tags = [g["name"].strip() for g in entry.get("genres") or [] if g.get("name")]

        self._novel_title = novel.title
        soup = self.scraper.get_soup(novel.url)
        prose = None
        for h2 in soup.select("h2"):
            if h2.text == "Synopsis":
                node = h2.next_sibling
                while node and node.name != "div":
                    node = node.next_sibling
                prose = node
                break
        if prose:
            novel.synopsis = "\n".join(
                p.get_text(separator=" ", strip=True) for p in prose.find_all("p") if p.text
            )

        rows = self._chapter_rows(slug)
        now = datetime.now(timezone.utc)
        locked = [c for c in rows if _is_locked(c, now)]
        if locked:
            logger.info(
                "%s: skipped %d patron-locked chapters of %d",
                slug,
                len(locked),
                len(rows),
            )
        for row in reversed(rows):
            if _is_locked(row, now):
                continue
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=f"{_SITE}/series/{slug}/{row['slug']}",
                    title=(row.get("title") or "").strip(),
                )
            )

    def _chapter_rows(self, slug: str) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        seen = set()
        total: Optional[int] = None
        for page in range(1, _MAX_CHAPTER_PAGES + 1):
            url = f"{_SITE}/series/{slug}/chapters?sortOrder=desc"
            if page > 1:
                url += f"&page={page}"
            payload = _rsc_payload(self.scraper.get(url).text)
            if total is None:
                match = _TOTAL.search(payload)
                total = int(match.group(1)) if match else 0
            items = _rsc_value(payload, '"chapters":[')
            if not isinstance(items, list):
                break
            fresh = [c for c in items if isinstance(c, dict) and c.get("id") not in seen]
            if not fresh:
                break
            for c in fresh:
                seen.add(c["id"])
            rows.extend(fresh)
            if len(rows) >= total:
                break
        if total and len(rows) < total:
            logger.warning("%s: listed %d of %d chapters", slug, len(rows), total)
        return rows

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        article = soup.select_one("article.chapter-content")
        if not article:
            raise LNException(f"No chapter body (locked or moved): {chapter.url}")
        content = article.select_one(".content-rendered") or article
        for h3 in content.find_all("h3", recursive=False)[:1]:
            if h3.text == self._novel_title:
                h3.decompose()
        body = self.cleaner.extract_contents(content)
        if not body.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        chapter.body = body
