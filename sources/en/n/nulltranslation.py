"""NullTranslation (nulltranslation.com) — English translations of Chinese web novels.

The catalogue comes from the site's JSON API (``/api/book/search``), the
chapter list and novel metadata from the App Router flight (RSC) payload of
the book page, and the bodies are sealed ciphertext in the flight payload of
each chapter page.

Cipher scheme: the ``chapterContent`` value is a base64 blob; ``raw = atob``,
``iv = raw[:12]``, ``ciphertext = raw[12:]`` (ciphertext || 16-byte GCM tag,
no AAD, no gzip), AES-GCM decrypt, then UTF-8 decode. The 32-byte AES key is
served by ``GET /api/chapter/key``.
"""

import base64
import binascii
import html
import json
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import unquote_plus, urlencode, urlparse

from Crypto.Cipher import AES

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_BOOK_RE = re.compile(r"/book/([^/?#]+)")
_CHAPTER_RE = re.compile(r"/chapter/([^/?#]+)")
_CONTENT_REF_RE = re.compile(r'"chapterContent":"\$([0-9a-f]+)"')
_CONTENT_INLINE_RE = re.compile(r'"chapterContent":"([A-Za-z0-9+/=]{40,})"')
_PREMIUM_RE = re.compile(r'"isPremium"\s*:\s*true')
_GENRE_LINK_RE = re.compile(r"/all\?genre=([^\"&]+)")
_CREDIT_RE = re.compile(r"^\*\*?(?:Translator|Editor)\s*:", re.IGNORECASE)
_SEPARATOR_RE = re.compile(r"^(?:={3,}|-{3,}|_{3,}|\*{3,})$")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_LEADING_LABEL_RE = re.compile(
    r"^(?:summary|synopsis|copywriting|copywriter|introduction"
    r"|one-sentence synopsis|one-sentence summary)\s*:\s*",
    re.IGNORECASE,
)
_MAX_RESULTS = 50
_GROUP = "NullTranslationGroup"
_STATUS = {
    "COMPLETED": "Completed",
    "ONGOING": "Ongoing",
    "HIATUS": "Hiatus",
}
_STATUS_LABEL = {"COMPLETED": "Completed", "ONGOING": "Ongoing", "HIATUS": "Hiatus"}
_ADULT_TAGS = {"adult", "mature", "smut"}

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


def _gcm_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    if len(key) != 32:
        raise ValueError(f"AES-256-GCM needs a 32-byte key, got {len(key)}")
    if len(data) < 16:
        raise ValueError("GCM payload shorter than its tag")
    cipher = AES.new(key, AES.MODE_GCM, nonce=iv)
    try:
        return bytes(cipher.decrypt_and_verify(data[:-16], data[-16:]))
    except ValueError as e:
        raise ValueError("GCM tag mismatch: wrong key or tampered payload") from e


def _str_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    out: List[str] = []
    for item in value:
        if isinstance(item, str) and item.strip() and item.strip() not in out:
            out.append(item.strip())
    return out


def _status(value: Any) -> str:
    return _STATUS.get(str(value or "").strip().upper(), "Unknown")


def _blurb(value: Any) -> str:
    """The site description with its leading ``Summary:``-style label removed."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    text = _LEADING_LABEL_RE.sub("", text, count=1).lstrip()
    return text.strip()


def _body_html(text: str) -> str:
    """Decrypted plain text -> ``<p>`` paragraphs, header/credits dropped."""
    lines = text.splitlines()
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1
    if (
        index + 1 < len(lines)
        and lines[index].strip().lower().startswith("chapter")
        and re.fullmatch(r"={3,}", lines[index + 1].strip())
    ):
        index += 2

    paras: List[str] = []
    current: List[str] = []

    def flush() -> None:
        if current:
            joined = " ".join(current).strip()
            if joined:
                escaped = html.escape(joined, quote=False)
                paras.append("<p>" + _BOLD_RE.sub(r"<strong>\1</strong>", escaped) + "</p>")
            current.clear()

    for line in lines[index:]:
        stripped = line.strip()
        if not stripped or _SEPARATOR_RE.fullmatch(stripped):
            flush()
            continue
        if _CREDIT_RE.match(stripped):
            flush()
            continue
        current.append(stripped)
    flush()
    return "".join(paras)


class NullTranslationCrawler(CrawlerTemplate):
    base_url = ["https://nulltranslation.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    _key_cache: Optional[bytes] = None

    def initialize(self) -> None:
        self._key_cache = None

    # -- catalogue API ------------------------------------------------- #

    def _catalogue_page(self, page: int, query: str) -> "tuple[List[Dict[str, Any]], int]":
        url = f"{self.scraper.origin}api/book/search?" + urlencode({"page": page, "search": query})
        data = self.scraper.get_json(url)
        if not isinstance(data, dict):
            return [], 0
        content = data.get("content")
        items = (
            [item for item in content if isinstance(item, dict)]
            if isinstance(content, list)
            else []
        )
        total = data.get("totalPages")
        return items, total if isinstance(total, int) and total > 0 else 0

    def _search_result(self, record: Dict[str, Any]) -> Optional[SearchResult]:
        book_id = record.get("id")
        title = record.get("title")
        if not isinstance(book_id, str) or not book_id:
            return None
        if not isinstance(title, str) or not title.strip():
            return None
        info_parts: List[str] = []
        num_chapters = record.get("numChapters")
        if isinstance(num_chapters, int) and num_chapters > 0:
            info_parts.append(f"{num_chapters} chapters")
        status_raw = str(record.get("translationStatus") or "").strip().upper()
        if status_raw:
            info_parts.append(_STATUS_LABEL.get(status_raw, status_raw.title()))
        cover = record.get("coverUrl")
        return SearchResult(
            title=title.strip(),
            url=f"{self.scraper.origin}book/{book_id}",
            info=" | ".join(info_parts),
            cover=self.absolute_url(cover if isinstance(cover, str) else "") or None,
        )

    def search(self, query: str) -> List[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        results: List[SearchResult] = []
        page = 0
        while len(results) < _MAX_RESULTS:
            content, total_pages = self._catalogue_page(page, query)
            if not content:
                break
            for record in content:
                result = self._search_result(record)
                if result is not None:
                    results.append(result)
                    if len(results) >= _MAX_RESULTS:
                        break
            page += 1
            if total_pages and page >= total_pages:
                break
        return results[:_MAX_RESULTS]

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        match = _BOOK_RE.search(urlparse(novel.url or "").path)
        if not match:
            raise LNException(f"Cannot find book id in {novel.url!r}")
        book_id = match.group(1)
        page_html = str(self.scraper.get(novel.url).text)
        if "unable to provide access to this book" in page_html:
            raise LNException(f"Book is copyrighted/unavailable on NullTranslation: {novel.url}")
        payload = _rsc_payload(page_html)

        book: Optional[Dict[str, Any]] = None
        wrapped = _rsc_value(payload, '"book":{')
        if isinstance(wrapped, dict):
            book = wrapped
        if book is None:
            candidates = _rsc_objects(payload, re.compile(r'\{"id":"' + re.escape(book_id) + r'"'))
            book = next((c for c in candidates if "numChapters" in c), None)
        if book is None:
            raise LNException(f"Novel not found: {novel.url}")

        title = book.get("title")
        novel.title = title.strip() if isinstance(title, str) else ""
        author = book.get("author")
        novel.author = author.strip() if isinstance(author, str) else ""

        novel.cover_url = ""
        if novel.title:
            alt = json.dumps(novel.title, ensure_ascii=False)[1:-1]
            cover_match = re.search(
                r'"src":"(https://[^"]+)","alt":"' + re.escape(alt) + r'"', payload
            )
            if cover_match:
                novel.cover_url = cover_match.group(1)
        novel.genres = _str_list([unquote_plus(g) for g in _GENRE_LINK_RE.findall(payload)])
        novel.tags = _str_list(_rsc_value(payload, '"tags":['))
        novel.synopsis = ""
        for obj in _rsc_objects(payload, re.compile(r'\{"description":"')):
            description = obj.get("description")
            if isinstance(description, str) and description and not description.startswith("$"):
                novel.synopsis = _blurb(description)
                break
        novel.is_adult = any(tag.lower() in _ADULT_TAGS for tag in novel.genres + novel.tags)
        novel.status = _status(book.get("translationStatus"))
        novel.translators = [_GROUP]
        novel.editors = [_GROUP]

        chapter_objs = _rsc_objects(
            payload,
            re.compile(r'\{"id":"[A-Za-z0-9_-]+","bookId":"' + re.escape(book_id) + r'"'),
        )

        def sort_key(item: "tuple[int, Dict[str, Any]]") -> "tuple[int, int, int]":
            order, obj = item
            number = obj.get("chapterNumber")
            return (0, number, order) if isinstance(number, int) else (1, 0, order)

        novel.volumes = []
        novel.chapters = []
        seen = set()
        for _, obj in sorted(enumerate(chapter_objs), key=sort_key):
            chapter_id = obj.get("id")
            if not isinstance(chapter_id, str) or not chapter_id or chapter_id in seen:
                continue
            seen.add(chapter_id)
            chapter_title = obj.get("title")
            novel.add_chapter(
                title=chapter_title.strip() if isinstance(chapter_title, str) else "",
                url=f"{self.scraper.origin}book/{book_id}/chapter/{chapter_id}",
                volume=1,
            )
        if novel.chapters:
            novel.add_volume(id=1)
        else:
            raise LNException(f"No chapters found on {novel.url}")
        logger.info(
            "%s: %d chapters (flat list; every chapter object has volume 0)",
            novel.title,
            len(novel.chapters),
        )

    # -- chapter body -------------------------------------------------- #

    def _aes_key(self, refresh: bool = False) -> bytes:
        cached = self._key_cache
        if cached is not None and not refresh:
            return cached
        data = self.scraper.get_json(f"{self.scraper.origin}api/chapter/key")
        key_b64 = data.get("key") if isinstance(data, dict) else None
        if not isinstance(key_b64, str) or not key_b64:
            raise LNException("No AES key served by /api/chapter/key")
        try:
            key = base64.b64decode(key_b64)
        except (ValueError, binascii.Error) as e:
            raise LNException(f"Cannot decode chapter key: {e}") from e
        if len(key) != 32:
            raise LNException(f"Unexpected chapter key length: {len(key)}")
        self._key_cache = key
        return key

    def _chapter_blob(self, payload: str) -> Optional[str]:
        """The base64 ``chapterContent`` blob: inline, or via its flight row."""
        ref_match = _CONTENT_REF_RE.search(payload)
        if ref_match:
            head = re.search(
                r"(?:^|\n)" + re.escape(ref_match.group(1)) + r":A([0-9a-f]+),",
                payload,
            )
            if not head:
                return None
            b64_len = 4 * ((int(head.group(1), 16) + 2) // 3)
            blob = payload[head.end() : head.end() + b64_len]
            return blob if len(blob) == b64_len else None
        inline = _CONTENT_INLINE_RE.search(payload)
        return inline.group(1) if inline else None

    def download_chapter(self, chapter: Chapter) -> None:
        url = self.absolute_url(chapter.url)
        match = _CHAPTER_RE.search(urlparse(url or "").path)
        chapter_id = match.group(1) if match else ""
        if not chapter_id:
            raise LNException(f"Cannot find the sealed payload in {chapter.url}")
        payload = _rsc_payload(str(self.scraper.get(url).text) if url else "")
        if _PREMIUM_RE.search(payload):
            logger.info("Chapter %s is premium/locked; skipping", chapter.url)
            raise LNException(f"Chapter is premium/locked: {chapter.url}")
        blob = self._chapter_blob(payload)
        if not blob:
            raise LNException(f"Cannot find the sealed payload in {chapter.url}")
        try:
            raw = base64.b64decode(blob)
        except (ValueError, binascii.Error) as e:
            raise LNException(f"Cannot decode chapter {chapter.url}: {e}") from e
        if len(raw) <= 12 + 16:
            raise LNException(f"Empty chapter body: {chapter.url}")
        try:
            plain = _gcm_decrypt(self._aes_key(), raw[:12], raw[12:])
        except ValueError:
            try:
                plain = _gcm_decrypt(self._aes_key(refresh=True), raw[:12], raw[12:])
            except ValueError as e:
                raise LNException(f"Cannot decrypt chapter {chapter.url}: {e}") from e
        try:
            text = plain.decode("utf-8")
        except UnicodeDecodeError as e:
            raise LNException(f"Chapter {chapter.url} is not UTF-8: {e}") from e
        body = _body_html(text)
        if not body:
            raise LNException(f"Empty chapter body: {chapter.url}")
        chapter.body = body
