"""ZenithTLS (zenithtls.com) — English translations of Korean web novels.

Catalogue and bodies come from the site's own Payload CMS REST API
(``/api/novels``, ``/api/chapters``) and from the Next.js App Router flight
payload of each chapter page. There is no author and no
ongoing/completed status field in the API, so ``novel.author`` stays unset,
the translator goes to ``novel.translators`` and the status is
``Unknown``. ``volumeNumber`` was null on every chapter of every
novel sampled (kiss-the-ground, first-snow, three more), so chapters form
one flat list.

Chapter bodies are sealed ciphertext in the flight payload
(``sealedContent {v, s, iv, d}``). The site's JS decrypts them as:
HKDF-SHA256 (IKM ``zenith:chapter-text:...``, salt = b64url(s),
info ``zenith-chapter-v1``, 32 bytes), AES-256-GCM decrypt (tag = last 16
bytes of ``d``, no AAD), then gunzip, giving a Payload Lexical JSON
document. ``d`` may be a ``$<rowid>`` reference into the RSC rows.

Locked chapters: a chapter doc with ``price > 0`` is paywalled (its payload
decrypts to private-use glyph garbage), so those are skipped in
``read_novel`` and counted in the log; a chapter that turns out
locked at download raises ``LNException``, while a missing sealed
payload raises ``LNException`` (a format change must not silently drop
chapters as "paywalled").
Measured live: 108 novels; e.g. the-true-ending-of-a-certain-hero
376 chapters (50 free / 326 locked), first-snow 120 (30 / 90),
kiss-the-ground 270 (60 / 210). Catalog-wide 5484 free / 3500 locked and
72 of 108 novels are at least 80% free.

Adult: ``is_adult`` is set per novel, from its own tags/genres
(``_ADULT_TAGS``). Measured live: only 9 of 108 novels carry the
``R-18`` tag and 25 carry an Adult/Mature/R-18/Smut genre (first-snow
and kiss-the-ground included), so the catalogue is not dominantly
adult; it centres on BL/Yaoi romance.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import re
import secrets
from typing import Any, cast
from urllib.parse import unquote, urlencode, urlparse
import zlib

from Crypto.Cipher import AES

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    SearchResult,
    Volume,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOME = "https://zenithtls.com/"
_IKM = b"zenith:chapter-text:7f3c9a1e5b2d48c6a0e4f9b1d3c7e2a8"
_INFO = b"zenith-chapter-v1"
_SERIES_RE = re.compile(r"/series/([^/?#]+)")
_CHAPTER_RE = re.compile(r"/chapter/([^/?#]+)")
_ID_RE = re.compile(r"[0-9a-f]{24}")
_GLYPH_RE = re.compile(r'"glyph":(?P<value>null|[^,}]+)')
_LOCKED_RE = re.compile(r'"contentLocked":true')
_MAX_CHAPTER_PAGES = 200
_ADULT_TAGS = {"r18", "r-18", "rated 18", "adult", "mature", "smut"}

_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[\d+,"((?:\\.|[^"\\])*)"\]\)')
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


def _rsc_payload(html_text: str) -> str:
    parts: list[str] = []
    for raw in _RSC_PUSH.findall(html_text):
        try:
            parts.append(json.loads(f'"{raw}"'))
        except ValueError:
            continue
    return "".join(parts)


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


def _rsc_rows(raw: bytes | str) -> dict[str, str | bytes]:
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    rows: dict[str, str | bytes] = {}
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


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _hkdf_sha256(ikm: bytes, salt: bytes, info: bytes, length: int = 32) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    output = b""
    block = b""
    counter = 1
    while len(output) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        output += block
        counter += 1
    return output[:length]


def _gcm_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    if len(key) != 32:
        raise ValueError(f"AES-256-GCM needs a 32-byte key, got {len(key)}")
    if len(data) < 16:
        raise ValueError("GCM payload shorter than its tag")
    cipher = AES.new(key, AES.MODE_GCM, nonce=iv)
    return cipher.decrypt_and_verify(data[:-16], data[-16:])


def _block_text(node: Any) -> str:
    """All text under one Lexical node, leaves concatenated in order."""
    if not isinstance(node, dict):
        return ""
    parts: list[str] = []
    text = node.get("text")
    if isinstance(text, str):
        parts.append(text)
    if node.get("type") == "linebreak":
        parts.append("\n")
    children = node.get("children")
    if isinstance(children, list):
        parts.extend(_block_text(child) for child in children)
    return "".join(parts)


def _lexical_html(data: Any) -> str:
    """One ``<p>`` per top-level Lexical block, empty blocks skipped."""
    root = data.get("root") if isinstance(data, dict) else None
    blocks = root.get("children") if isinstance(root, dict) else None
    if not isinstance(blocks, list):
        return ""
    paras: list[str] = []
    for block in blocks:
        text = _block_text(block).strip()
        if text:
            paras.append(f"<p>{html.escape(text, quote=False)}</p>")
    return "".join(paras)


def _cover_url(doc: dict[str, Any]) -> str | None:
    cover = doc.get("cover")
    if isinstance(cover, dict):
        url = cover.get("url")
        return str(url) if isinstance(url, str) and url else None
    return str(cover) if isinstance(cover, str) and cover.startswith("http") else None


def _names(doc: dict[str, Any], field: str, subfield: str) -> list[str]:
    out: list[str] = []
    items = doc.get(field)
    if not isinstance(items, list):
        return out
    for item in items:
        value = item.get(subfield) if isinstance(item, dict) else item
        if isinstance(value, str) and value.strip():
            out.append(value.strip())
    return out


def _translator(doc: dict[str, Any]) -> str | None:
    translator = doc.get("translator")
    if isinstance(translator, dict):
        username = translator.get("username")
        return str(username) if isinstance(username, str) and username.strip() else None
    return str(translator) if isinstance(translator, str) and translator.strip() else None


class ZenithTLSCrawler(CrawlerTemplate):
    base_url = ["https://zenithtls.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    # -- API helpers --------------------------------------------------- #

    def _api(self, collection: str, params: dict[str, Any]) -> dict[str, Any]:
        url = f"{_HOME}api/{collection}?{urlencode(params)}"
        data = self.scraper.get_json(url)
        return cast(dict[str, Any], data) if isinstance(data, dict) else {}

    def _docs(self, collection: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        docs = self._api(collection, params).get("docs")
        if not isinstance(docs, list):
            return []
        return [d for d in docs if isinstance(d, dict)]

    def _search_result(self, doc: dict[str, Any]) -> SearchResult | None:
        novel_id = doc.get("id")
        title = doc.get("title")
        if not isinstance(novel_id, str) or not novel_id:
            return None
        if not isinstance(title, str) or not title.strip():
            return None
        info_parts: list[str] = []
        latest = doc.get("latestPublishedChapterNumber")
        if isinstance(latest, int) and latest > 0:
            info_parts.append(f"Latest chapter: {latest}")
        rating = doc.get("rating")
        if isinstance(rating, (int, float)) and rating:
            info_parts.append(f"Rating: {rating}")
        return SearchResult(
            title=title.strip(),
            url=f"{_HOME}series/{novel_id}",
            info=" | ".join(info_parts),
            cover=self.absolute_url(_cover_url(doc), page_url=_HOME) or "",
        )

    # -- search --------------------------------------------------------- #

    def search(self, query: str) -> list[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        docs = self._docs(
            "novels",
            {"where[title][like]": query, "limit": 50, "depth": 1},
        )
        results = [r for d in docs if (r := self._search_result(d)) is not None]
        return results[:50]

    # -- novel info ---------------------------------------------------- #

    def _novel_doc(self) -> dict[str, Any]:
        match = _SERIES_RE.search(urlparse(self.novel_url or "").path)
        if not match:
            raise LNException(f"Cannot find series id in {self.novel_url!r}")
        segment = unquote(match.group(1)).strip()
        if _ID_RE.fullmatch(segment):
            data = self.scraper.get_json(f"{_HOME}api/novels/{segment}?depth=1")
            if isinstance(data, dict) and data.get("id"):
                return cast(dict[str, Any], data)
            raise LNException(f"No novel {segment} on ZenithTLS")
        docs = self._docs(
            "novels",
            {"where[slug][equals]": segment, "limit": 1, "depth": 1},
        )
        if not docs:
            raise LNException(f"No novel with slug {segment!r} on ZenithTLS")
        return docs[0]

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        doc = self._novel_doc()
        slug = doc.get("slug")
        if not isinstance(slug, str) or not slug.strip():
            raise LNException(f"Novel without slug on ZenithTLS: {novel.url!r}")
        slug = slug.strip()

        title = doc.get("title")
        novel.title = title.strip() if isinstance(title, str) else ""
        novel.language = self.language
        synopsis = doc.get("synopsis")
        novel.synopsis = synopsis.strip() if isinstance(synopsis, str) else ""
        novel.cover_url = self.absolute_url(_cover_url(doc), page_url=_HOME) or ""
        novel.genres = _names(doc, "genres", "name")
        novel.tags = _names(doc, "tags", "tag")
        novel.is_adult = any(t.lower() in _ADULT_TAGS for t in novel.genres + novel.tags)
        translator = _translator(doc)
        novel.translators = [translator] if translator else []
        novel.status = "Unknown"

        skipped = 0
        page = 1
        while page <= _MAX_CHAPTER_PAGES:
            data = self._api(
                "chapters",
                {
                    "where[novel.slug][equals]": slug,
                    "limit": 100,
                    "page": page,
                    "depth": 0,
                    "sort": "chapterNumber",
                },
            )
            docs = data.get("docs")
            if not isinstance(docs, list) or not docs:
                break
            for item in docs:
                if not isinstance(item, dict):
                    continue
                if item.get("_status") not in (None, "published"):
                    continue
                price = item.get("price")
                if isinstance(price, (int, float)) and price > 0:
                    skipped += 1
                    continue
                chapter_id = item.get("id")
                if not isinstance(chapter_id, str) or not chapter_id:
                    continue
                chapter_title = item.get("title")
                novel.chapters.append(
                    Chapter(
                        id=len(novel.chapters) + 1,
                        title=chapter_title.strip() if isinstance(chapter_title, str) else "",
                        url=f"{_HOME}chapter/{chapter_id}",
                        volume=1,
                    )
                )
            if not data.get("hasNextPage"):
                break
            page += 1
        if novel.chapters:
            novel.volumes = [Volume(id=1)]
        else:
            raise LNException(f"No chapters found on {novel.url} ({skipped} locked skipped)")
        logger.info(
            "%s: %d free chapters, %d locked skipped",
            novel.title,
            len(novel.chapters),
            skipped,
        )

    # -- chapter body -------------------------------------------------- #

    def _sealed(self, chapter_id: str) -> tuple[dict[str, Any], str] | None:
        """(sealedContent, payload) via the RSC endpoint, HTML as fallback."""
        rsc_url = f"{_HOME}chapter/{chapter_id}?_rsc={secrets.token_hex(4)}"
        payload = str(self.scraper.get(rsc_url, headers={"RSC": "1"}).text)
        sealed = _rsc_value(payload, '"sealedContent":{')
        if isinstance(sealed, dict):
            return sealed, payload
        html_payload = _rsc_payload(str(self.scraper.get(f"{_HOME}chapter/{chapter_id}").text))
        sealed = _rsc_value(html_payload, '"sealedContent":{')
        if isinstance(sealed, dict):
            return sealed, html_payload
        return None

    def download_chapter(self, chapter: Chapter) -> None:
        match = _CHAPTER_RE.search(urlparse(chapter.url or "").path)
        chapter_id = (
            unquote(match.group(1)) if match else chapter.url.rstrip("/").rsplit("/", 1)[-1]
        )
        if not chapter_id:
            raise LNException(f"Cannot find the sealed payload in {chapter.url}")
        found = self._sealed(chapter_id)
        if found is None:
            raise LNException(f"Cannot find the sealed payload in {chapter.url}")
        sealed, payload = found
        if _LOCKED_RE.search(payload):
            raise LNException(f"Locked chapter: {chapter.url}")
        glyph = _GLYPH_RE.search(payload)
        if glyph is not None and glyph.group("value") != "null":
            raise LNException(f"Glyph-mapped chapter, refusing to store it: {chapter.url}")
        salt = sealed.get("s")
        iv = sealed.get("iv")
        data_ref = sealed.get("d")
        if isinstance(data_ref, str) and data_ref.startswith("$"):
            row = _rsc_rows(payload).get(data_ref[1:])
            data_ref = row.decode("utf-8", "replace") if isinstance(row, bytes) else row
        if not (
            isinstance(salt, str)
            and isinstance(iv, str)
            and isinstance(data_ref, str)
            and salt
            and iv
            and data_ref
        ):
            raise LNException(f"Cannot find the sealed payload in {chapter.url}")
        try:
            key = _hkdf_sha256(_IKM, _b64url_decode(salt), _INFO, 32)
            plain = _gcm_decrypt(key, _b64url_decode(iv), _b64url_decode(data_ref))
            raw = zlib.decompress(plain, 16 + zlib.MAX_WBITS)
            data = json.loads(raw)
        except (ValueError, zlib.error) as e:
            raise LNException(f"Cannot decrypt chapter {chapter.url}: {e}") from e
        body = _lexical_html(data)
        if not body:
            raise LNException(f"Empty chapter body: {chapter.url}")
        chapter.body = body
