"""lorepress.net — Next.js App Router (RSC), human translations from Japanese/Chinese.

Routes (all server-rendered, no API):

* ``GET /browse``                        catalog: every novel on one page (``a.bw-gcard``)
* ``GET /novel/<slug>?tab=about``        novel metadata (``dl`` fields) and synopsis
* ``GET /read/<slug>/<n>``               one chapter. Its RSC payload also lists every
                                         chapter of the novel (``chapters``) and the
                                         volumes (``volumes``), so one request is enough
                                         for the chapter list.
* ``GET /read/<slug>/<n>``               the chapter body is the ``rd-body`` block of the
                                         same RSC payload, as ``dangerouslySetInnerHTML``
                                         strings, one per paragraph.

There is no search route. ``search`` filters the ``/browse`` catalog by title.

Chapters with ``status: "patreon"`` are paid early access and are not posted yet
(``isPosted: false``). They are left out of the chapter list and counted in the log.
Measured on the one novel with a full chapter list: 20 of 139 chapters (14%).

Volumes are labelled "Volume N" from the ``volumes`` list (names are null on the site).
"""

import json
import logging
import re
from typing import Any, Dict, List
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    SearchResult,
    SoupTemplate,
    parse_status,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[\d+,"((?:\\.|[^"\\])*)"\]\)')
_HTML_VALUE = re.compile(r'"__html":"((?:\\.|[^"\\])*)"')
_BODY_MARK = '"className":"rd-body"'
_SUPPORT_MARK = '"className":"rd-support"'
_ZERO_WIDTH = re.compile("[\u200b\u200c\u200d\u2060\ufeff]")


# -- RSC helper (App Router) ---------------------------------------------- #


def rsc_payload(html: str) -> str:
    """Joined text of the React Server Component flight payload."""
    parts: List[str] = []
    for raw in _RSC_PUSH.findall(html):
        try:
            parts.append(json.loads(f'"{raw}"'))
        except ValueError:
            continue
    return "".join(parts)


def rsc_array(payload: str, key: str) -> List[Any]:
    """The JSON array that follows ``"<key>":[`` in ``payload`` (first match)."""
    index = payload.find(f'"{key}":[')
    if index < 0:
        return []
    start = index + len(f'"{key}":')
    end = _balanced_end(payload, start)
    if end < 0:
        return []
    try:
        value = json.loads(payload[start:end])
    except ValueError:
        return []
    return value if isinstance(value, list) else []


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


def rsc_body_html(payload: str) -> List[str]:
    """``__html`` paragraph strings of the chapter body (``rd-body`` block).

    The page streams a placeholder ``rd-body`` first, then the real one. The block
    that runs up to ``rd-support`` (chapter support widget) with the most strings wins.
    """
    best: List[str] = []
    for mark in re.finditer(re.escape(_BODY_MARK), payload):
        end = payload.find(_SUPPORT_MARK, mark.end())
        segment = payload[mark.end() : end if end > 0 else len(payload)]
        found: List[Any] = []
        for raw in _HTML_VALUE.findall(segment):
            try:
                found.append(json.loads(f'"{raw}"'))
            except ValueError:
                continue
        if len(found) > len(best):
            best = found
    return best


# -- helpers --------------------------------------------------------------- #


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _paragraph_html(raw: str) -> str:
    """One paragraph of the body: keep italics and bold, drop every other tag."""
    soup = BeautifulSoup(_ZERO_WIDTH.sub("", raw), "html.parser")
    for tag in soup.find_all(True):
        if tag.name in ("em", "i"):
            tag.name = "i"
        elif tag.name in ("strong", "b"):
            tag.name = "b"
        else:
            tag.unwrap()
    text = _clean(soup.decode_contents())
    return f"<p>{text}</p>" if text else ""


def _chapter_title(row: Dict[str, Any]) -> str:
    title = _clean(row.get("title"))
    base = row.get("chapterBase")
    if base:
        part = row.get("part")
        label = f"Chapter {base}" + (f" Part {part}" if part else "")
        return f"{label} - {title}" if title else label
    if title:
        return title
    return f"Chapter {row.get('number')}"


class LorePressCrawler(SoupTemplate):
    base_url = ["https://lorepress.net/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _novel_slug(self, url: str) -> str:
        match = re.search(r"/novel/([^/?#]+)", url)
        return match.group(1) if match else ""

    def _novel_url(self, slug: str) -> str:
        return f"{self._home()}novel/{quote(slug)}"

    def _catalog(self) -> List[SearchResult]:
        soup = self.scraper.make_soup(self.scraper.get(f"{self._home()}browse").text)
        rows: List[SearchResult] = []
        seen = set()
        for card in soup.select('a.bw-gcard[href^="/novel/"]'):
            slug = str(card["href"]).split("/novel/", 1)[1].split("?")[0].split("/")[0]
            if not slug or slug in seen:
                continue
            seen.add(slug)
            heading = card.select_one("h2, h3") or card.select_one("img")
            title = (
                _clean(heading.get_text(" ", strip=True))
                if heading is not None and heading.name != "img"
                else _clean(heading.get("alt") if heading is not None else "")
            )
            text = _clean(card.get_text(" ", strip=True))
            status = re.search(r"\b(Ongoing|Complete|Completed|Hiatus)\b", text)
            count = re.search(r"\b(\d+)\s*ch\b", text)
            info = " | ".join(
                part
                for part in (
                    status.group(1) if status else "",
                    f"{count.group(1)} chapters" if count else "",
                )
                if part
            )
            image = card.select_one("img")
            cover = urljoin(self._home(), str(image["src"])) if image and image.get("src") else None
            rows.append(
                SearchResult(
                    title=title,
                    url=self._novel_url(slug),
                    info=info,
                    cover=cover,
                )
            )
        return rows

    # -- Crawler API --------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        needle = _clean(query).lower()
        if not needle:
            return []
        return [row for row in self._catalog() if needle in row.title.lower()]

    def read_novel(self, novel: Novel) -> None:
        slug = self._novel_slug(novel.url)
        if not slug:
            raise LNException(f"Cannot determine novel slug from {novel.url!r}")
        url = self._novel_url(slug)

        about = self.scraper.make_soup(self.scraper.get(f"{url}?tab=about").text)

        heading = about.select_one("h1")
        novel.title = _clean(heading.get_text(" ", strip=True) if heading else "")

        fields: Dict[str, Any] = {}
        genres: List[str] = []
        for label in about.select("dt"):
            value = label.next_sibling
            while value and value.name != "dd":
                value = value.next_sibling
            if not value:
                continue
            key = _clean(label.get_text()).lower()
            fields[key] = _clean(value.get_text(" ", strip=True))
            if key == "genres":
                genres = [_clean(a.get_text()) for a in value.select("a") if _clean(a.get_text())]

        novel.author = fields.get("author", "")
        translator = fields.get("translator", "")
        if translator:
            novel.translators = [translator]
        original = fields.get("original title", "")
        if original:
            novel.alternative_titles = [original]
        novel.tags = genres
        novel.status = parse_status(fields.get("status", "").lower()) or NovelStatus.unknown.value

        blurb = about.select_one(".np-about__synopsis")
        if blurb:
            novel.synopsis = "\n".join(
                _clean(p.get_text(" ", strip=True))
                for p in blurb.select("p")
                if _clean(p.get_text())
            )

        for image in about.select("img"):
            src = str(image.get("src") or "")
            if "/uploads/" in src:
                novel.cover_url = urljoin(self._home(), src)
                break

        first = f"{self._home()}read/{quote(slug)}/1"
        payload = rsc_payload(self.scraper.get(first).text)
        rows = rsc_array(payload, "chapters")
        volumes = rsc_array(payload, "volumes")

        volume_numbers: Dict[Any, Any] = {}
        for vol in volumes:
            number = vol.get("number")
            if isinstance(number, int):
                volume_numbers[vol.get("id")] = number
                name = _clean(vol.get("name"))
                novel.add_volume(id=number, title=name or f"Volume {number}")

        free = 0
        priced = 0
        unposted = 0
        illustrations = 0
        for row in sorted(
            (r for r in rows if isinstance(r.get("number"), int)),
            key=lambda r: r["number"],
        ):
            if row.get("status") != "free":
                priced += 1
                continue
            if row.get("isPosted") is False:
                unposted += 1
                continue
            if row.get("chapterType") == "illustrations":
                # image-only plates: no text to download
                illustrations += 1
                continue
            free += 1
            volume = volume_numbers.get(row.get("volumeId")) or row.get("volumeNumber") or 1
            novel.add_chapter(
                url=f"{url.replace('/novel/', '/read/')}/{row['number']}",
                title=_chapter_title(row),
                volume=volume,
            )
        logger.info(
            "%s: %d free chapters, %d patreon chapters skipped, %d not posted, %d image-only plates skipped",
            novel.title,
            free,
            priced,
            unposted,
            illustrations,
        )
        if not novel.chapters:
            logger.warning("No free chapters found for %s", url)

    def download_chapter(self, chapter: Chapter) -> None:
        payload = rsc_payload(self.scraper.get(chapter.url).text)
        paragraphs = [_paragraph_html(raw) for raw in rsc_body_html(payload)]
        body = "\n".join(p for p in paragraphs if p)
        if not body:
            raise LNException(f"No chapter body in {chapter.url}")
        chapter.body = body
