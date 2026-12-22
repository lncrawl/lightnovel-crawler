# -*- coding: utf-8 -*-
from html import escape
import json
import logging
import re
from typing import Any, Iterable, List
from urllib.parse import quote, urlencode

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
    Volume,
    parse_status,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_SEARCH_LIMIT = 20
_CHAPTER_START = re.compile(r'\{"id":"[0-9a-f-]{36}","title":')
_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[\d+,"((?:\\.|[^"\\])*)"\]\)')


def _rsc_payload(html: str) -> str:
    parts: list[str] = []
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


def _rsc_objects(payload: str, start: re.Pattern[str]) -> List[dict[str, Any]]:
    found: List[dict[str, Any]] = []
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


def _names(value: Any) -> List[str]:
    items = value if isinstance(value, list) else [value]
    names: List[str] = []
    for item in items:
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, str) and name.strip() and name.strip() not in names:
            names.append(name.strip())
    return names


def _unique(values: Iterable[Any]) -> List[str]:
    out: List[str] = []
    for value in values:
        value = str(value or "").strip()
        if value and value not in out:
            out.append(value)
    return out


class PenguinSquadCrawler(CrawlerTemplate):
    base_url = ["https://penguin-squad.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _novel_slug(self, url: str = "") -> str:
        match = re.search(r"/novels/([^/?#]+)", url or self.novel_url)
        return match.group(1) if match else ""

    def _cards(self, soup: Any) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        base = self.base_url[0]
        for link in soup.select('a[href^="/novels/"]'):
            href = str(link.get("href") or "").split("?")[0]
            slug = href[len("/novels/") :]
            title_tag = link.select_one("h3")
            if not slug or "/" in slug or slug in seen or not title_tag:
                continue
            seen.add(slug)
            genre = link.select_one("p")
            image = link.select_one("img")
            results.append(
                SearchResult(
                    title=title_tag.get_text(" ", strip=True),
                    url=f"{base}novels/{quote(slug)}",
                    info=genre.get_text(" ", strip=True) if genre else "",
                    cover=image_url(self, image) if image else None,
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        soup = self.scraper.get_soup(f"{self.base_url[0]}search?{urlencode({'q': query})}")
        return self._cards(soup)[:_SEARCH_LIMIT]

    def read_novel(self, novel: Novel) -> None:
        slug = self._novel_slug(novel.url)
        if not slug:
            raise LNException(f"Cannot determine novel slug from {novel.url!r}")
        url = f"{self.base_url[0]}novels/{quote(slug)}"
        html = self.scraper.get(url).text
        soup = self.scraper.make_soup(html)

        book: dict[str, Any] = {}
        for script in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(script.string or script.get_text() or "")
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("@type") == "Book":
                book = data
                break

        title = book.get("name") if isinstance(book.get("name"), str) else ""
        if not title:
            heading = soup.select_one("h1")
            title = heading.get_text(" ", strip=True) if heading else ""
        novel.title = title.strip()
        novel.author = ", ".join(_names(book.get("author")))
        novel.translators = _names(book.get("translator"))
        novel.alternative_titles = _names(book.get("translationOfWork"))

        image = book.get("image")
        if isinstance(image, list):
            image = image[0] if image else None
        if isinstance(image, dict):
            image = image.get("url")
        if not isinstance(image, str) or not image:
            meta = soup.select_one('meta[property="og:image"]')
            image = str(meta.get("content") or "") if meta else ""
        novel.cover_url = self.absolute_url(image) if image else ""

        meta = soup.select_one('meta[name="description"]')
        novel.synopsis = str(meta.get("content") or "").strip() if meta else ""

        novel.status = NovelStatus.unknown.value
        for node in soup.select("span"):
            key = node.text.strip().lower()
            parsed = parse_status(key)
            if parsed is not None:
                novel.status = parsed
                break

        novel.genres = _unique(
            a.get_text(" ", strip=True) for a in soup.select('a[href^="/novels?genre="]')
        )
        novel.tags = _unique(
            a.get_text(" ", strip=True) for a in soup.select('a[href^="/novels?tag="]')
        )

        rows: dict[int, Any] = {}
        for obj in _rsc_objects(_rsc_payload(html), _CHAPTER_START):
            number = obj.get("chapter_number")
            if isinstance(number, int) and obj.get("slug"):
                rows.setdefault(number, obj)

        locked = 0
        novel.volumes.append(Volume(id=1, title="Volume 1"))
        for number in sorted(rows):
            row = rows[number]
            if row.get("premium"):
                locked += 1
                continue
            novel.add_chapter(
                title=str(row.get("title") or "").strip(),
                url=f"{url}/{quote(str(row['slug']))}",
                volume=1,
            )
        logger.info(
            "%s: %d free chapters, %d premium chapters skipped",
            novel.title,
            len(novel.chapters),
            locked,
        )
        if not novel.chapters:
            logger.warning("No free chapters found for %s", url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.make_soup(self.scraper.get(chapter.url).text)
        reader = soup.select_one("div.reader-content")
        if not reader:
            chapter.body = ""
            return
        if "Unlock this chapter" in reader.get_text(" "):
            chapter.body = ""
            return
        paragraphs: List[str] = []
        for para in reader.find_all("p"):
            if "sr-only" in str(para.get("class") or "").split():
                continue
            text = para.get_text(" ", strip=True)
            if text:
                paragraphs.append(f"<p>{escape(text)}</p>")
        chapter.body = "\n".join(paragraphs)
