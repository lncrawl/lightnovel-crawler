import base64
import hashlib
import logging
import re
from typing import Any, Dict, Iterable, List, Tuple
from urllib.parse import urlencode

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SIGN_KEY = "d3dGiJc651gSQ8w1"
_APP_VERSIONS = [
    "73720",
    "73700",
    "73620",
    "73600",
    "73500",
    "73420",
    "73400",
    "73328",
    "73325",
    "73320",
    "73300",
    "73220",
    "73200",
    "73100",
    "73000",
    "72900",
    "72820",
    "72800",
    "70720",
    "62010",
    "62112",
]
_DETAIL_API = "https://api-bc.wtzw.com/api/v1/reader/detail"
_CATALOG_API = "https://api-ks.wtzw.com/api/v1/chapter/chapter-list"
_CONTENT_API = "https://api-ks.wtzw.com/api/v1/chapter/content"
_SEARCH_API = "https://api-bc.wtzw.com/search/v1/words"

_AES_KEY = bytes.fromhex("32343263636238323330643730396531")
_BOOK_ID_RE = re.compile(r"/shuku/(\d+)")
_CHAPTER_ID_RE = re.compile(r"-(\d+)/?$")
_TAGS_RE = re.compile(r"<[^>]+>")


# --------------------------------------------------------------------------- #
# Vendored AES-128-CBC decryption (the site's chapter payload is AES-encrypted).
# --------------------------------------------------------------------------- #


def _make_sbox() -> Tuple[List[int], List[int]]:
    sbox = [0] * 256
    p = q = 1
    while True:
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)
        q ^= (q << 1) & 0xFF
        q ^= (q << 2) & 0xFF
        q ^= (q << 4) & 0xFF
        if q & 0x80:
            q ^= 0x09
        x = (
            q
            ^ ((q << 1) | (q >> 7))
            ^ ((q << 2) | (q >> 6))
            ^ ((q << 3) | (q >> 5))
            ^ ((q << 4) | (q >> 4))
        ) & 0xFF
        sbox[p] = x ^ 0x63
        if p == 1:
            break
    sbox[0] = 0x63
    inv = [0] * 256
    for i, value in enumerate(sbox):
        inv[value] = i
    return sbox, inv


_SBOX, _INV_SBOX = _make_sbox()
_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36]


def _xtime(a: int) -> int:
    a <<= 1
    return (a ^ 0x11B) & 0xFF if a & 0x100 else a & 0xFF


def _gmul(a: int, b: int) -> int:
    result = 0
    while b:
        if b & 1:
            result ^= a
        a = _xtime(a)
        b >>= 1
    return result


def _expand_key(key: bytes) -> List[List[int]]:
    words = [list(key[i * 4 : i * 4 + 4]) for i in range(4)]
    for i in range(4, 44):
        temp = list(words[i - 1])
        if i % 4 == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[b] for b in temp]
            temp[0] ^= _RCON[i // 4 - 1]
        words.append([words[i - 4][j] ^ temp[j] for j in range(4)])
    return [sum(words[4 * r : 4 * r + 4], []) for r in range(11)]


def _decrypt_block(block: bytes, round_keys: List[List[int]]) -> bytes:
    state = [[block[c * 4 + r] for c in range(4)] for r in range(4)]

    def add_round_key(rk: List[int]) -> None:
        for c in range(4):
            for r in range(4):
                state[r][c] ^= rk[c * 4 + r]

    add_round_key(round_keys[10])
    for rnd in range(9, 0, -1):
        for r in range(1, 4):
            state[r] = state[r][-r:] + state[r][:-r]
        for r in range(4):
            for c in range(4):
                state[r][c] = _INV_SBOX[state[r][c]]
        add_round_key(round_keys[rnd])
        for c in range(4):
            a = [state[r][c] for r in range(4)]
            state[0][c] = _gmul(a[0], 14) ^ _gmul(a[1], 11) ^ _gmul(a[2], 13) ^ _gmul(a[3], 9)
            state[1][c] = _gmul(a[0], 9) ^ _gmul(a[1], 14) ^ _gmul(a[2], 11) ^ _gmul(a[3], 13)
            state[2][c] = _gmul(a[0], 13) ^ _gmul(a[1], 9) ^ _gmul(a[2], 14) ^ _gmul(a[3], 11)
            state[3][c] = _gmul(a[0], 11) ^ _gmul(a[1], 13) ^ _gmul(a[2], 9) ^ _gmul(a[3], 14)
    for r in range(1, 4):
        state[r] = state[r][-r:] + state[r][:-r]
    for r in range(4):
        for c in range(4):
            state[r][c] = _INV_SBOX[state[r][c]]
    add_round_key(round_keys[0])

    out = bytearray(16)
    for c in range(4):
        for r in range(4):
            out[c * 4 + r] = state[r][c]
    return bytes(out)


def _aes128_cbc_decrypt(key: bytes, data: bytes) -> bytes:
    round_keys = _expand_key(key)
    out = bytearray()
    prev = data[:16]
    for i in range(16, len(data), 16):
        plain = _decrypt_block(data[i : i + 16], round_keys)
        out += bytes(a ^ b for a, b in zip(plain, prev))
        prev = data[i : i + 16]
    if out:
        pad = out[-1]
        if 0 < pad <= 16:
            out = out[:-pad]
    return bytes(out)


def _decrypt_content(encoded: str) -> str:
    raw = base64.b64decode(encoded)
    if len(raw) <= 16 or len(raw) % 16:
        return ""
    return _aes128_cbc_decrypt(_AES_KEY, raw).decode("utf-8", "ignore")


def _as_html(text: str) -> str:
    parts = [line.strip() for line in re.split(r"[\r\n]+", text or "")]
    return "".join(f"<p>{p}</p>" for p in parts if p)


def _sign(params: Dict[str, Any]) -> Dict[str, Any]:
    text = "".join(k + "=" + str(params[k]) for k in sorted(params)) + _SIGN_KEY
    params["sign"] = hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()
    return params


def _seeded_pick(seed: str, options: List[str]) -> str:
    digest = hashlib.md5(seed.encode(), usedforsecurity=False).digest()
    return options[int.from_bytes(digest[:4], "big") % len(options)]


def _signed_headers(seed: str) -> Dict[str, Any]:
    version = _seeded_pick(seed, _APP_VERSIONS)
    headers = {
        "AUTHORIZATION": "",
        "app-version": version,
        "application-id": "com.****.reader",
        "channel": "unknown",
        "net-env": "1",
        "platform": "android",
        "qm-params": "",
        "reg": "0",
    }
    text = "".join(k + "=" + str(headers[k]) for k in sorted(headers)) + _SIGN_KEY
    headers["sign"] = hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()
    return headers


class QimaoCrawler(CrawlerTemplate):
    base_url = "https://www.qimao.com/"
    language = "zh"
    can_search = True

    @staticmethod
    def _book_id(url: str) -> str:
        match = _BOOK_ID_RE.search(url or "")
        if not match:
            raise LNException(f"Cannot find book id in {url!r}")
        return match.group(1)

    def _api(self, url: str, params: Dict[str, Any], seed: str) -> Any:
        query = urlencode(_sign(dict(params)))
        return self.scraper.get_json(f"{url}?{query}", headers=_signed_headers(seed))

    def _site(self) -> str:
        return self.scraper.origin.rstrip("/")

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        data = self._api(
            _SEARCH_API,
            {
                "wd": query,
                "extend": "",
                "tab": "0",
                "gender": "0",
                "refresh_state": "8",
                "page": "1",
                "is_short_story_user": "0",
            },
            "00000000",
        )
        results: List[SearchResult] = []
        for item in ((data or {}).get("data") or {}).get("books") or []:
            book_id = item.get("id")
            title = _TAGS_RE.sub("", item.get("title") or "").strip()
            if not book_id or not title:
                continue
            info = " | ".join(str(x) for x in (item.get("author"), item.get("words_num")) if x)
            result = SearchResult(
                title=title,
                url=f"{self._site()}/shuku/{book_id}/",
                info=info,
            )
            image_link = item.get("image_link")
            if image_link:
                result["cover"] = self.absolute_url(image_link)
            results.append(result)
        return results[:10]

    def read_novel(self, novel: Novel) -> None:
        book_id = self._book_id(novel.url)
        data = (self._api(_DETAIL_API, {"id": book_id}, book_id) or {}).get("data") or {}
        if not data:
            raise LNException(f"No metadata for Qimao book {book_id}")

        novel.title = (data.get("title") or "").strip()
        novel.author = (data.get("author") or "").strip()
        cover = data.get("image_link") or data.get("thumb_image_link")
        if cover:
            novel.cover_url = self.absolute_url(cover)
        novel.synopsis = (data.get("intro") or "").strip()
        novel.tags = [
            t.get("title", "").strip() for t in (data.get("book_tag_list") or []) if t.get("title")
        ]
        novel.genres = [
            c.strip()
            for c in (data.get("category1_name"), data.get("category2_name"))
            if c and str(c).strip()
        ]
        for genre in novel.genres:
            if genre not in novel.tags:
                novel.tags.append(genre)
        novel.status = (
            NovelStatus.completed.value
            if int(data.get("is_over") or 0)
            else NovelStatus.ongoing.value
        )
        alias = (data.get("alias_title") or "").strip()
        if alias:
            novel.alternative_titles = [alias]
        novel.original_publisher = data.get("source_name") or "七猫中文网"

        catalog = (self._api(_CATALOG_API, {"id": book_id, "chapter_ver": "0"}, book_id) or {}).get(
            "data"
        ) or {}
        chapter_list = catalog.get("chapter_lists") or []
        if not chapter_list:
            raise LNException(f"No chapters found for Qimao book {book_id}")

        novel.add_volume(id=1, title="正文")
        for item in sorted(
            chapter_list,
            key=lambda c: int(c.get("chapter_sort") or c.get("index") or 0),
        ):
            chapter_id = item.get("id")
            if not chapter_id:
                continue
            novel.add_chapter(
                title=(item.get("title") or f"第{len(novel.chapters) + 1}章").strip(),
                url=f"{self._site()}/shuku/{book_id}-{chapter_id}/",
                volume=1,
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        book_id = self._book_id(self.novel_url or chapter.url)
        match = _CHAPTER_ID_RE.search(chapter.url or "")
        if not match:
            chapter.body = ""
            return
        chapter_id = match.group(1)
        data = (
            self._api(_CONTENT_API, {"id": book_id, "chapterId": chapter_id}, book_id) or {}
        ).get("data") or {}
        chapter.body = _as_html(_decrypt_content(data.get("content") or ""))
