"""Inner Child Reads (inner-child-reads.com): English human translations.

Chapter bodies are obfuscated per chapter: the text in ``div.post-content``
is private-use glyphs (U+E000..U+F8FF) rendered by a per-chapter ``STPFont``
WOFF (``/wp-content/uploads/scrambled-text/f-<n>-<hash>.woff``) whose cmap
maps each PUA codepoint to a glyph ID. The WOFF is fetched with
``Referer: https://inner-child-reads.com/`` (a plain GET returns a 404 page)
and parsed with the stdlib only: 44-byte WOFF header, 20-byte table
directory entries, ``zlib.decompress`` for the ``cmap`` table, cmap format 4
(format 12 handled too). Glyph IDs then map to text by a fixed table (the
font keeps Open Sans glyph order): gid 4..97 -> ``chr(gid + 29)``, plus the
62 specials in ``_SPECIAL_GLYPHS`` (accented letters, curly quotes, dashes).
Every PUA codepoint in a body must decode through that table; a glyph the
table does not know raises ``LNException`` — glyphs are never stored.

Catalogue/search: novel pages are WordPress pages. The header menu
(``#main-menu``) groups them under Completed / Ongoing / Short Stories /
Dropped; that menu is the browse listing (no ranking page exists) and the
set of novel URLs search results are filtered against. Search itself is the
WP REST search endpoint with ``subtype=page`` (the HTML ``?s=`` search
returns chapter posts, not novels). The ``/category/novels/`` archive 404s
and the completed/ongoing category archives list chapter posts, so neither
is usable as a novel listing.

Novel pages: ``h1.page-title``, ``.np-cover img``, ``.np-synopsis p``,
``.np-meta`` (status span, author link), ``.np-genres a`` and
``ul.np-chapter-list li a``. All chapter rows are in the HTML, including the
ones hidden by CSS (``.np-hidden``); there are no locked chapters.
The chapter list is not in reading order (the first block runs newest-first),
so chapters are sorted by the number in their titles (extras last, by
their own numbers). The site shows no adult marking, so ``is_adult`` is
only set from an explicit adult/erotica/18+ genre tag if one ever appears.

The translator's support block (``div.support-section``: the "Ways to Support"
title, the Ko-fi / Discord / schedule / education-project pleas) and the
``nav.chapter-navigation`` footer repeat on almost every chapter and are removed
through ``cleaner.bad_css``; the Translator Notes list that often follows is
content and stays.

Verified live: Genius Mechanic (384 chapters), A Lunatic Says He Loves Me
(52, incl. 3 extras), After Winning the Esports Championship… (165), all
unlocked; decoded bodies are clean English with zero PUA codepoints left.
"""

from html import unescape
import logging
import re
import struct
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse
import zlib

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    SoupTemplate,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_SITE = "https://inner-child-reads.com"
_FONT_RE = re.compile(r"STPFont[^}]*?url\('([^']+)'\)")
_FONT_FALLBACK_RE = re.compile(r"(https?://[^'\s)]*scrambled-text/[^'\s)]+\.woff)")
_CHAPTER_NUM_RE = re.compile(r"chapter\s*(\d+)(?:\.(\d+))?", re.IGNORECASE)
_EXTRA_NUM_RE = re.compile(r"\bextra\s*(\d+)(?:\.(\d+))?", re.IGNORECASE)
_SIDE_NUM_RE = re.compile(r"\bside\s*stor(?:y|ies)\s*(\d+)?(?:\.(\d+))?", re.IGNORECASE)
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.cancelled.value,
}
_JUNK_TAGS = {"toc", "novel"}
_ADULT_TAGS = {"adult", "erotica", "18+", "+18"}
# Glyph ID -> character for IDs above 97 (see module docstring).
_SPECIAL_GLYPHS: Dict[int, str] = {
    121: "·",
    130: "À",
    131: "Á",
    132: "Â",
    133: "Ã",
    134: "Ä",
    135: "Å",
    137: "Ç",
    138: "È",
    139: "É",
    140: "Ê",
    141: "Ë",
    142: "Ì",
    143: "Í",
    144: "Î",
    145: "Ï",
    147: "Ñ",
    148: "Ò",
    149: "Ó",
    150: "Ô",
    151: "Õ",
    152: "Ö",
    155: "Ù",
    156: "Ú",
    157: "Û",
    158: "Ü",
    159: "Ý",
    162: "à",
    163: "á",
    164: "â",
    165: "ã",
    166: "ä",
    167: "å",
    169: "ç",
    170: "è",
    171: "é",
    172: "ê",
    173: "ë",
    174: "ì",
    175: "í",
    176: "î",
    177: "ï",
    179: "ñ",
    180: "ò",
    181: "ó",
    182: "ô",
    183: "õ",
    184: "ö",
    187: "ù",
    188: "ú",
    189: "û",
    190: "ü",
    191: "ý",
    193: "ÿ",
    513: "–",
    514: "—",
    517: "‘",
    518: "’",
    521: "“",
    522: "”",
    526: "•",
    527: "…",
}


def _glyph_char(gid: int) -> Optional[str]:
    char = _SPECIAL_GLYPHS.get(gid)
    if char is not None:
        return char
    return chr(gid + 29) if 4 <= gid <= 97 else None


def _woff_pua_map(data: bytes) -> Dict[int, str]:
    """PUA codepoint -> character, from a WOFF's cmap (stdlib only)."""
    if len(data) < 44 or data[:4] != b"wOFF":
        raise LNException("Inner Child Reads font is not a WOFF file")
    fields = struct.unpack(">4sIIHHIIHHIIII", data[:44])
    num_tables = fields[3]
    tables: dict[str, bytes] = {}
    for i in range(num_tables):
        entry = data[44 + 20 * i : 64 + 20 * i]
        if len(entry) < 20:
            raise LNException("Truncated WOFF table directory")
        tag, offset, comp_len, orig_len, _check = struct.unpack(">4sIIII", entry)
        raw = data[offset : offset + comp_len]
        if comp_len < orig_len:
            try:
                raw = zlib.decompress(raw)
            except zlib.error as exc:
                raise LNException(f"Cannot decompress WOFF cmap: {exc}") from exc
        tables[tag.decode("latin1")] = raw
    cmap = tables.get("cmap")
    if cmap is None or len(cmap) < 4:
        raise LNException("WOFF has no cmap table")

    count = struct.unpack(">H", cmap[2:4])[0]
    subs: Dict[Tuple[int, int], int] = {}
    for i in range(count):
        record = cmap[4 + 8 * i : 12 + 8 * i]
        if len(record) < 8:
            break
        platform, encoding, offset = struct.unpack(">HHI", record)
        subs[(platform, encoding)] = offset
    base = subs.get((3, 1), subs.get((0, 3)))
    if base is None:
        if not subs:
            raise LNException("WOFF cmap has no subtable")
        base = next(iter(subs.values()))
    if base + 2 > len(cmap):
        raise LNException("WOFF cmap subtable out of range")
    fmt = struct.unpack(">H", cmap[base : base + 2])[0]

    gid_by_cp: Dict[int, int] = {}
    if fmt == 4:
        seg_count = struct.unpack(">H", cmap[base + 6 : base + 8])[0] // 2
        ends_at = base + 14
        starts_at = ends_at + 2 * seg_count + 2
        deltas_at = starts_at + 2 * seg_count
        ranges_at = deltas_at + 2 * seg_count
        ends = struct.unpack(f">{seg_count}H", cmap[ends_at : ends_at + 2 * seg_count])
        starts = struct.unpack(f">{seg_count}H", cmap[starts_at : starts_at + 2 * seg_count])
        deltas = struct.unpack(f">{seg_count}h", cmap[deltas_at : deltas_at + 2 * seg_count])
        ranges = struct.unpack(f">{seg_count}H", cmap[ranges_at : ranges_at + 2 * seg_count])
        for seg in range(seg_count):
            for cp in range(starts[seg], ends[seg] + 1):
                if cp == 0xFFFF:
                    continue
                if ranges[seg] == 0:
                    gid = (cp + deltas[seg]) & 0xFFFF
                else:
                    addr = ranges_at + ranges[seg] + 2 * seg + 2 * (cp - starts[seg])
                    gid = struct.unpack(">H", cmap[addr : addr + 2])[0]
                    if gid:
                        gid = (gid + deltas[seg]) & 0xFFFF
                if gid and 0xE000 <= cp <= 0xF8FF:
                    gid_by_cp[cp] = gid
    elif fmt == 12:
        groups = struct.unpack(">I", cmap[base + 12 : base + 16])[0]
        for i in range(groups):
            addr = base + 16 + 12 * i
            start_cp, end_cp, gid = struct.unpack(">III", cmap[addr : addr + 12])
            for cp in range(max(start_cp, 0xE000), min(end_cp, 0xF8FF) + 1):
                gid_by_cp[cp] = gid + (cp - start_cp)
    else:
        raise LNException(f"Unsupported WOFF cmap format {fmt}")

    out: Dict[int, str] = {}
    for cp, gid in gid_by_cp.items():
        char = _glyph_char(gid)
        if char is not None:
            out[cp] = char
    return out


def _chapter_sort_key(index: int, title: str) -> Tuple[int, int, int, int]:
    """Reading-order bucket: prologue, chapters, extras/side stories, epilogue."""
    lowered = title.lower()
    if "prologue" in lowered:
        return (0, 0, 0, index)
    m = _CHAPTER_NUM_RE.search(title)
    if m:
        return (1, int(m.group(1)), int(m.group(2) or 0), index)
    m = _EXTRA_NUM_RE.search(title) or _SIDE_NUM_RE.search(title)
    if m:
        return (2, int(m.group(1) or 0), int(m.group(2) or 0), index)
    if "epilogue" in lowered:
        return (3, 0, 0, index)
    return (1, index, 0, index)


def _path_key(url: str) -> str:
    return urlparse(url).path.rstrip("/").lower()


class InnerChildReadsCrawler(SoupTemplate):
    base_url = ["https://inner-child-reads.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog: Optional[List[Tuple[str, str]]] = None
        # The translator's support block (Ko-fi, Discord, schedule, education project)
        # and the chapter nav at the end of every body are not the chapter.
        self.cleaner.bad_css.update(
            {".support-section", ".support-title", ".cta-box", ".chapter-navigation"}
        )

    # -- catalogue (header menu) ----------------------------------------- #

    def _menu_catalog(self) -> List[Tuple[str, str]]:
        if self._catalog is not None:
            return self._catalog
        soup = self.scraper.get_soup(f"{_SITE}/")
        menu = soup.find("ul", id="main-menu")
        if not menu:
            for a in soup.find_all("a"):
                if a.get_text(" ", strip=True) == "Novels":
                    menu = a.closest("ul")
                    break
        catalog: List[Tuple[str, str]] = []
        if menu:
            seen: Set[str] = set()

            def walk(ul: PageSoup, branch: Optional[str]) -> None:
                for li in ul.find_all("li", recursive=False):
                    link = li.find("a", recursive=False)
                    if not link:
                        continue
                    label = link.get_text(" ", strip=True)
                    sub = li.find("ul", recursive=False)
                    if sub:
                        walk(sub, branch or label)
                    elif branch and not branch.startswith("Information"):
                        href = str(link.get("href") or "")
                        if (
                            href
                            and re.fullmatch(r"/[^/]+/?", urlparse(href).path)
                            and _path_key(href) not in seen
                        ):
                            seen.add(_path_key(href))
                            catalog.append((label, self.absolute_url(href, f"{_SITE}/")))

            walk(menu, None)
        self._catalog = catalog
        return catalog

    # -- search / browse ------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        novel_paths = {_path_key(url) for _title, url in self._menu_catalog()}
        data = self.scraper.get_json(
            f"{_SITE}/wp-json/wp/v2/search",
            params={
                "search": query,
                "type": "post",
                "subtype": "page",
                "per_page": 50,
            },
        )
        results: List[SearchResult] = []
        for item in data if isinstance(data, list) else []:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "")
            if _path_key(url) not in novel_paths:
                continue  # glossary/info pages also match the WP search
            raw_title = item.get("title")
            if isinstance(raw_title, dict):
                raw_title = raw_title.get("rendered")
            title = unescape(str(raw_title or "")).strip()
            if title and url:
                results.append(SearchResult(title=title, url=url))
        return results[:50]

    # -- novel ----------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        heading = soup.select_one("h1.page-title") or soup.find("h1")
        if not heading:
            raise LNException(f"No novel title on {novel.url}")
        novel.title = heading.get_text(" ", strip=True)

        cover = soup.select_one(".np-cover img")
        if cover:
            novel.cover_url = image_url(self, cover, novel.url)

        synopsis = soup.select_one(".np-synopsis")
        if synopsis:
            novel.synopsis = "\n\n".join(
                p.get_text(" ", strip=True)
                for p in synopsis.find_all("p")
                if p.get_text(" ", strip=True)
            )

        for aka in soup.select(".np-aka"):
            text = aka.get_text(" ", strip=True)
            if text.lower().startswith("raws:"):
                value = text[len("raws:") :].strip()
                if value:
                    novel.alternative_titles = [value]
                break

        novel.author = ""
        status_text = ""
        status_span = soup.select_one(".np-meta .np-status")
        if status_span:
            status_text = status_span.get_text(strip=True).lower()
        novel.status = _STATUS.get(status_text, NovelStatus.unknown.value)
        for span in soup.select(".np-meta span"):
            if "author:" in span.get_text(" ", strip=True).lower():
                link = span.find("a")
                if link:
                    # The site's author link text carries a stray ")".
                    novel.author = link.get_text(" ", strip=True).removesuffix(")")
                break

        tags: List[str] = []
        for a in soup.select(".np-genres a"):
            name = a.get_text(" ", strip=True)
            if name and name.lower() not in _JUNK_TAGS and name not in tags:
                tags.append(name)
        novel.tags = tags
        if any(t.lower() in _ADULT_TAGS for t in tags):
            novel.is_adult = True

        entries: List[Tuple[int, int, int, int, str, str]] = []
        seen: Set[str] = set()
        for index, a in enumerate(soup.select("ul.np-chapter-list li a")):
            url = self.absolute_url(str(a.get("href") or ""), novel.url)
            if not url or url in seen:
                continue
            seen.add(url)
            title = a.get_text(" ", strip=True)
            if title.lower().startswith(novel.title.lower()):
                rest = title[len(novel.title) :].lstrip(" :｜-").strip()
                if rest:
                    title = rest
            entries.append((*_chapter_sort_key(index, title), url, title))
        entries.sort(key=lambda e: e[:4])
        for _bucket, _num, _sub, _idx, url, title in entries:
            novel.add_chapter(url=url, title=title)

    # -- chapter body ---------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        response = self.scraper.get(chapter.url)
        raw = response.text
        has_pua = any(0xE000 <= ord(c) <= 0xF8FF for c in raw)
        font_match = _FONT_RE.search(raw) or _FONT_FALLBACK_RE.search(raw)
        if font_match:
            font_url = self.absolute_url(font_match.group(1), chapter.url)
            font = self.scraper.get(font_url).content
            char_by_cp = _woff_pua_map(font)
            missing = sorted(
                {ord(c) for c in raw if 0xE000 <= ord(c) <= 0xF8FF and ord(c) not in char_by_cp}
            )
            if missing:
                raise LNException(
                    f"{chapter.url}: {len(missing)} PUA glyph(s) missing from "
                    f"the chapter font map (first: U+{missing[0]:04X}); "
                    f"refusing to store glyphs"
                )
            raw = raw.translate(char_by_cp)
        elif has_pua:
            raise LNException(f"No STPFont WOFF on {chapter.url} but body is PUA glyphs")
        if any(0xE000 <= ord(c) <= 0xF8FF for c in raw):
            raise LNException(f"{chapter.url}: PUA glyphs remain after decoding")

        soup = self.scraper.make_soup(raw)
        container = soup.select_one("div.post-content")
        if not container:
            raise LNException(f"No chapter body: {chapter.url}")
        for p in list(container.find_all("p")):
            text = p.get_text(" ", strip=True)
            if "prev" in text.lower() and "next" in text.lower() and "«" in text:
                p.decompose()
        chapter.body = self.cleaner.extract_contents(container)
