from html import escape
import json
import logging
import re
from typing import Any, Dict, Iterable, List, Pattern, cast
from urllib.parse import quote

from bs4 import BeautifulSoup

from lncrawl.core import Chapter, Novel, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SEARCH_LIMIT = 20
_OBJ_START = re.compile(r'\{"id":\d+,"title":')
_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[\d+,"((?:\\.|[^"\\])*)"\]\)')


# -- Next.js App Router helpers -------------------------------------------- #


def _balanced_end(text: str, start: int) -> int:
    """Index just past the brace/bracket that closes the one at ``start``."""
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
    for raw in _RSC_PUSH.findall(html):
        try:
            parts.append(json.loads(f'"{raw}"'))
        except ValueError:
            continue
    return "".join(parts)


def _rsc_objects(payload: str, start: Pattern[str]) -> List[Dict[str, Any]]:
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


# -- parsing helpers ------------------------------------------------------- #


def _names(value: Any) -> List[str]:
    """Names from a list of strings or dicts with a ``name`` key."""
    if isinstance(value, str):
        value = [s for s in value.split(",")]
    items = value if isinstance(value, list) else []
    names: List[str] = []
    for item in items:
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, str) and name.strip() and name.strip() not in names:
            names.append(name.strip())
    return names


def _paragraphs(raw: str) -> str:
    """Synopsis text with one line per paragraph; HTML or plain text."""
    if "<" in raw:
        soup = BeautifulSoup(raw, "html.parser")
        parts = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        if not parts:
            parts = [soup.get_text(" ", strip=True)]
    else:
        parts = raw.splitlines()
    return "\n".join(part.strip() for part in parts if part.strip())


class DreamyTranslationsCrawler(Crawler):
    base_url = ["https://dreamy-translations.com/"]
    language = "en"
    request_rate_limit = 1
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    @staticmethod
    def _novel_slug(url: str) -> str:
        match = re.search(r"/novel/([^/?#]+)", url or "")
        return match.group(1) if match else ""

    def _catalog(self) -> List[Dict[str, Any]]:
        cached = getattr(self, "_catalog_cache", None)
        if cached is not None:
            return cast(List[Dict[str, Any]], cached)
        html = self.scraper.get(f"{self._home()}series").text
        rows: List[Dict[str, Any]] = []
        seen = set()
        for obj in _rsc_objects(_rsc_payload(html), _OBJ_START):
            slug = obj.get("slug")
            if not isinstance(slug, str) or not slug or "total_chapters" not in obj:
                continue
            if slug in seen:
                continue
            seen.add(slug)
            rows.append(obj)
        self._catalog_cache = rows
        return rows

    def _result(self, item: Dict[str, Any]) -> SearchResult:
        slug = item["slug"]
        author = item.get("author")
        return SearchResult(
            title=str(item.get("title") or "").strip(),
            url=f"{self._home()}novel/{quote(str(slug))}",
            info=str(author).strip() if author else "",
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        needle = (query or "").strip().lower()
        if not needle:
            return []
        results: List[SearchResult] = []
        for item in self._catalog():
            haystack = " ".join(str(item.get(key) or "") for key in ("title", "author")).lower()
            if needle in haystack:
                results.append(self._result(item))
                if len(results) >= _SEARCH_LIMIT:
                    break
        return results

    def read_novel(self, novel: Novel) -> None:
        slug = self._novel_slug(novel.url)
        if not slug:
            raise LNException(f"Cannot determine novel slug from {novel.url!r}")
        url = f"{self._home()}novel/{quote(slug)}"
        html = self.scraper.get(url).text
        soup = self.scraper.make_soup(html)
        payload = _rsc_payload(html)
        objects = _rsc_objects(payload, _OBJ_START)

        project = next(
            (o for o in objects if o.get("slug") == slug and "short_synopsis" in o),
            None,
        )
        if project is None:
            raise LNException(f"No project data found for {url}")

        novel.title = str(project.get("title") or "").strip()
        novel.author = ", ".join(_names(project.get("author")))
        raw_synopsis = project.get("synopsis") or project.get("short_synopsis") or ""
        novel.synopsis = _paragraphs(str(raw_synopsis))

        genres = project.get("genres")
        tags = project.get("tags")
        novel.genres = _names(genres)
        novel.tags = _names(tags)

        completed = project.get("completed")
        if completed is True:
            novel.status = "Completed"
        elif completed is False:
            novel.status = "Ongoing"
        else:
            novel.status = "Unknown"

        meta = soup.select_one('meta[property="og:image"]')
        if meta and meta.get("content"):
            novel.cover_url = self.absolute_url(str(meta.get("content") or ""))

        rows: Dict[int, Dict[str, Any]] = {}
        for obj in objects:
            if "index" in obj and "free" in obj and isinstance(obj.get("index"), int):
                rows.setdefault(int(obj["index"]), obj)

        locked = 0
        volume = novel.add_volume(id=1, title="Volume 1")
        for index in sorted(rows):
            row = rows[index]
            if not row.get("free"):
                locked += 1
                continue
            novel.add_chapter(
                title=str(row.get("title") or "").strip(),
                url=f"{url}/chapter/{index}",
                volume=volume.id,
            )
        logger.info(
            "%s: %d free chapters, %d locked chapters skipped",
            novel.title,
            len(novel.chapters),
            locked,
        )
        if not novel.chapters:
            logger.warning("No free chapters found for %s", url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.make_soup(self.scraper.get(self.build_chapter_url(chapter)).text)
        paragraphs: List[str] = []
        for para in soup.select("div.paragraph p.line"):
            text = para.get_text(" ", strip=True)
            # Skip illustration-only lines, the "View Cover" link and the
            # "#N. Title" heading that repeats the chapter title.
            if not text or text == "View Cover" or re.match(r"^#+\s*\d", text):
                continue
            paragraphs.append(f"<p>{escape(text)}</p>")
        chapter.body = "\n".join(paragraphs)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
