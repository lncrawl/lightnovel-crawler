"""nightjarreads.com — Next.js App Router (RSC), human translations from Chinese.

Routes (all server-rendered, no API):

* ``GET /search?q=<text>``           search: one page of results
* ``GET /novel/<slug>``              novel metadata (DOM and RSC) and the chapter
                                     plan: ``plan.free`` (100 rows a page, ``?page=N``)
                                     and ``plan.premium`` (advance chapters)
* ``GET /novel/<slug>/<n>``          chapter body: RSC object with ``body``, a list
                                     of ``{"kind": "paragraph", "lines": [...]}``

Advance (premium) chapters have ``body: null`` and no free route, so they are left
out of the chapter list and counted in the log.

The site footer line "Advance chapters at Nightjar Reads · nightjarreads.com" is
dropped from every chapter body.
"""

import html as html_lib
import json
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, quote, urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, SearchResult, SoupTemplate, parse_status
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_MAX_PLAN_PAGES = 40
_SLUG_START = re.compile(r'\{"slug":"')
_CHAPTER_START = re.compile(r'\{"novel"')
_PLAN_START = '"plan":'
_WATERMARK = re.compile(
    r"Advance chapters at Nightjar Reads|nightjarreads\.com|patreon|ko-?fi",
    re.IGNORECASE,
)
_END_MARK = re.compile(r"^\(?\s*end of (this|the) chapter\s*\)?$", re.IGNORECASE)
_TYPE_LABELS = {"original", "translation", "translated"}
_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[\d+,"((?:\\.|[^"\\])*)"\]\)')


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
    for raw in _RSC_PUSH.findall(html):
        try:
            parts.append(json.loads(f'"{raw}"'))
        except ValueError:
            continue
    return "".join(parts)


def _rsc_objects(payload: str, start: re.Pattern[str]) -> List[Dict[str, Any]]:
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


def _plan(payload: str) -> Optional[Dict[str, Any]]:
    """The ``plan`` object of a novel page (free and premium chapter rows)."""
    index = payload.find(_PLAN_START)
    if index < 0:
        return None
    start = index + len(_PLAN_START)
    end = _balanced_end(payload, start)
    if end < 0:
        return None
    try:
        plan = json.loads(payload[start:end])
    except ValueError:
        return None
    return plan if isinstance(plan, dict) else None


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _image_url(src: Any) -> Optional[str]:
    """Absolute cover URL; unwraps ``/_next/image?url=`` and skips avatars."""
    src = _clean(src)
    if not src:
        return None
    if src.startswith("/_next/image"):
        src = parse_qs(urlparse(src).query).get("url", [""])[0]
    if "/avatars/" in src:
        return None
    if src.startswith("//"):
        src = "https:" + src
    return src if src.startswith("http") else None


def _status(value: Any) -> str:
    return parse_status(_clean(value).lower()) or NovelStatus.unknown.value


def _body_html(body: Any) -> str:
    """Chapter body blocks to one ``<p>`` per paragraph, ``<br>`` between lines."""
    paragraphs: List[str] = []
    for block in body or []:
        if not isinstance(block, dict) or block.get("kind") != "paragraph":
            continue
        lines = [_clean(line) for line in block.get("lines") or [] if isinstance(line, str)]
        lines = [line for line in lines if line and not _END_MARK.match(line)]
        if not lines:
            continue
        text = "\n".join(lines)
        if _WATERMARK.search(text):
            continue
        paragraphs.append(
            "<p>" + "<br>".join(html_lib.escape(line, quote=False) for line in lines) + "</p>"
        )
    return "\n".join(paragraphs)


class NightjarReadsCrawler(SoupTemplate):
    base_url = ["https://nightjarreads.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: Optional[List[Dict[str, Any]]] = None

    def _novel_slug(self, url: str = "") -> str:
        match = re.search(r"/novel/([^/?#]+)", url or self.novel_url)
        return match.group(1) if match else ""

    def _novel_url(self, slug: str) -> str:
        return f"{self.scraper.origin}novel/{quote(slug)}"

    def search(self, query: str) -> List[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        html = self.scraper.get(f"{self.scraper.origin}search?q={quote(query)}").text
        soup = self.scraper.make_soup(html)
        results: List[SearchResult] = []
        seen = set()
        for item in soup.select("li"):
            link = item.select_one('a[href^="/novel/"]')
            if not link:
                continue
            href = str(link.get("href") or "")
            slug = href.split("/novel/", 1)[1].split("/")[0].split("?")[0]
            if not slug or slug in seen:
                continue
            seen.add(slug)
            title_tag = item.select_one("p.font-medium") or link
            meta_tag = item.find("p", class_="mt-0.5")
            meta = _clean(meta_tag.get_text(" ", strip=True)) if meta_tag else ""
            info = " | ".join(part.strip() for part in meta.split("·") if part.strip())
            image = item.select_one("img")
            results.append(
                SearchResult(
                    title=_clean(title_tag.get_text(" ", strip=True)),
                    url=self._novel_url(slug),
                    info=info,
                    cover=_image_url(image.get("src")) if image else None,
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        slug = self._novel_slug(novel.url)
        if not slug:
            raise LNException(f"Cannot determine novel slug from {novel.url!r}")
        url = self._novel_url(slug)
        novel.url = url

        html = self.scraper.get(url).text
        soup = self.scraper.make_soup(html)
        payload = _rsc_payload(html)

        heading = soup.select_one("h1")
        novel.title = _clean(heading.get_text(" ", strip=True) if heading else "")

        fields: Dict[str, str] = {}
        for label in soup.select("dt"):
            value = label.next_sibling
            if not value or value.name != "dd":
                continue
            fields.setdefault(
                _clean(label.get_text()).lower(),
                _clean(value.get_text(" ", strip=True)),
            )
        novel.author = fields.get("author", "")
        translator = fields.get("translator", "")
        if translator:
            novel.translators = [translator]
        original = fields.get("original title", "")
        if original:
            novel.alternative_titles = [original]

        status = NovelStatus.unknown.value
        for chip in soup.select(".chip"):
            text = _clean(chip.get_text())
            if parse_status(text.lower()) is not None:
                status = _status(text)
                break
        novel.status = status

        genres: List[str] = []
        tags: List[str] = []
        for chip in soup.select(".chip"):
            text = _clean(chip.get_text())
            if text.startswith("#"):
                tag = _clean(text[1:])
                if tag and tag not in tags:
                    tags.append(tag)
        for row in soup.select("div.mt-3"):
            chips = row.select(".chip")
            if not chips:
                continue
            for chip in chips:
                text = _clean(chip.get_text())
                if not text or text.startswith("#") or parse_status(text.lower()) is not None:
                    continue
                if text.lower() in _TYPE_LABELS or text in genres:
                    continue
                genres.append(text)
            break
        novel.tags = genres + [t for t in tags if t not in genres]

        novel.synopsis = self._synopsis(payload)

        for image in soup.select("img"):
            cover = _image_url(image.get("src"))
            if cover and "assets.nightjarreads.com" in cover:
                novel.cover_url = cover
                break

        plan = _plan(payload) or {}
        free = plan.get("free") or {}
        premium = plan.get("premium") or {}
        free_rows = list(free.get("rows") or [])
        page_count = min(int(free.get("pageCount") or 1), _MAX_PLAN_PAGES)
        for page in range(2, page_count + 1):
            more = _plan(_rsc_payload(self.scraper.get(f"{url}?page={page}").text)) or {}
            rows = (more.get("free") or {}).get("rows") or []
            if not rows:
                break
            free_rows.extend(rows)

        by_number: Dict[int, Any] = {}
        for row in free_rows:
            number = row.get("number")
            if isinstance(number, int) and row.get("tier") == "free":
                by_number.setdefault(number, row)

        novel.add_volume(id=1, title="Volume 1")
        for number in sorted(by_number):
            row = by_number[number]
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                url=f"{url}/{number}",
                title=_clean(row.get("title")),
                volume=1,
            )

        locked = int(premium.get("total") or 0)
        logger.info(
            "%s: %d free chapters, %d advance chapters skipped",
            novel.title,
            len(novel.chapters),
            locked,
        )
        if not novel.chapters:
            logger.warning("No free chapters found for %s", url)

    def _synopsis(self, payload: str) -> str:
        index = payload.find('"paragraphs":[')
        if index < 0:
            return ""
        start = payload.find("[", index)
        end = _balanced_end(payload, start)
        if end < 0:
            return ""
        try:
            items = json.loads(payload[start:end])
        except ValueError:
            return ""
        paragraphs = [_clean(item) for item in items if isinstance(item, str)]
        return "\n".join(p for p in paragraphs if p)

    def download_chapter(self, chapter: Chapter) -> None:
        html = self.scraper.get(chapter.url).text
        payload = _rsc_payload(html)
        chapter_obj = next(
            (o for o in _rsc_objects(payload, _CHAPTER_START) if "body" in o),
            None,
        )
        if chapter_obj is None or not chapter_obj.get("body"):
            raise LNException(f"No chapter body in {chapter.url}")
        body = _body_html(chapter_obj["body"])
        if not body:
            raise LNException(f"Empty chapter body in {chapter.url}")
        chapter.body = body
