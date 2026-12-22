"""asw-tenan.blogspot.com (Aku Suka Web Novel, ASW): Indonesian fan
translations of Japanese web novels, Blogger, one label per novel
(``BloggerLabelTemplate``).

Catalog shape (verified against the posts feed): every novel has one index
post labelled with the novel label plus the generic ``Novel`` label; the
index post's title is the site's novel title and its body carries author,
genres/tags, synopsis and a cover in inconsistent ID/EN field layouts.
Chapter posts carry only the novel label. The ``PDF`` and ``Oneshot``
labels are download/one-shot buckets, never novels.

Some novels exist twice as parallel post sets: an English set and the
site's Indonesian set under a different label (the ``[Eng]``-marked
``Mushoku no Eiyuu`` against ``Mushoku no Eiyuu ID``; English-titled sets
for the same chapters as ``Penyihir Dosa Mematikan``, ``Gadis S-Rank`` and
``Aku Bisa Melihatnya``). The posts are distinct URLs, not co-labelled, so
catalogue entries are deduplicated generically from the summary feed: a
label is an English duplicate only when its newest chapter summaries
aggregate to English (core stopword scoring) and no chapter summary in
the label guesses Indonesian/Malay, so a mixed label stays in the
catalogue. An English-marked or English-summary post is dropped when
the same chapter number also exists in the label's other language
(mixed labels). An English-only label stays out of the catalogue; the
fully ``[Eng]``-marked label has no chapters left to open.

Machine translation is per novel, not site-wide: most novels credit a
human-monitored workflow (``dipantaw oleh ASW``, a named English/Japanese
source), while a minority openly credit Google Translate in chapter
headers (``Diterjemahkan oleh: Gugel Trenslet``, ``TL: gugeltrenslet``,
``(mtl-edit)``). A label whose chapter summaries carry such a credit in
at least three posts and a fifth of its chapters is treated as MTL:
filtered out of search and marked ``is_mtl`` when opened
directly. Isolated credited chapters in an otherwise clean novel are
kept.

Chapter titles arrive in shapes the shared numbering parser cannot read
(``Title - 89``, ``Title 16 – subtitle``, ``Title v5c49``, ``MCM 10-16``);
when the core parser finds no number the title is rewritten source-side
into a ``Chapter N`` form (arc-chapter ``A-B`` becomes the site's own
decimal ``A.B`` style). Explicit volume markers (``v5c49``, ``Vol 3
Chapter 6``) group chapters into volumes when a novel uses at least two.

Bodies come from the post page (feed summaries are stubs): the cover
image, chapter heading and source/monitor credit lines heading each post
are dropped, as are the trailing admin/thanks block, the anti-piracy
stolen-from line and the sponsor strap. PDF download posts are a
separate label and never enter a novel's chapter list.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import logging
import re
from typing import Any, cast
from urllib.parse import quote

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import (
    _MAX_PAGES,
    BloggerLabelTemplate,
    _alt_link,
    _clean_title,
    _publish_order,
)

logger = logging.getLogger(__name__)

_EN_STOPWORDS = {
    "the",
    "and",
    "of",
    "to",
    "in",
    "is",
    "that",
    "it",
    "was",
    "he",
    "she",
    "you",
    "with",
    "for",
    "his",
    "her",
    "they",
    "not",
    "on",
    "but",
}
_ID_STOPWORDS = {
    "yang",
    "dan",
    "di",
    "ini",
    "itu",
    "dengan",
    "untuk",
    "tidak",
    "aku",
    "kamu",
    "dia",
    "nya",
    "bisa",
    "gak",
    "nggak",
    "sudah",
    "akan",
    "saya",
    "awak",
    "kami",
    "boleh",
    "sangat",
    "hendak",
    "telah",
}


def guess_language(text: str) -> str:
    words = re.findall(r"[^\W\d_]+", (text or "").lower())
    if len(words) < 8:
        return ""
    en = sum(1 for w in words if w in _EN_STOPWORDS)
    idn = sum(1 for w in words if w in _ID_STOPWORDS)
    if en > idn and en >= 3:
        return "en"
    if idn > en and idn >= 3:
        return "id"
    return ""


class _ParsedTitle:
    def __init__(self, number: float | None) -> None:
        self.number = number


_CHAPTER_NUM_RE = re.compile(
    r"(?i)(?<![a-z])(?:chapter|chap|ch|bab|episode|ep|part)\.?\s*[-–—:]?\s*[#№°]?\s*"
    r"(\d+(?:[.,]\d+)?|[ivxlcdm]+)"
)
_LEADING_NUM_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)(?![0-9])(?:\s|[-:–—)|.]|$)")
_ROMAN_RE = re.compile(r"^M{0,4}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})$")
_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


def _number_value(raw: str) -> float | None:
    if any(c.isdigit() for c in raw):
        try:
            return float(raw.replace(",", "."))
        except ValueError:
            return None
    if len(raw) > 1 and not raw.isupper():
        return None
    text = raw.upper()
    if not _ROMAN_RE.match(text):
        return None
    total = 0
    previous = 0
    for char in reversed(text.lower()):
        value = _ROMAN_VALUES[char]
        total += -value if value < previous else value
        previous = max(previous, value)
    return float(total) if total else None


def parse_title(title: str) -> _ParsedTitle:
    text = (title or "").replace("\ufeff", "").strip()
    m = _CHAPTER_NUM_RE.search(text)
    if m:
        return _ParsedTitle(_number_value(m.group(1)))
    m = _LEADING_NUM_RE.match(text)
    if m:
        return _ParsedTitle(_number_value(m.group(1)))
    return _ParsedTitle(None)


_INDEX_LABEL = "Novel"
_FEED_PAGE_SIZE = 150
#: an English-version post, by the site's own title marker
_ENG_MARKER_RE = re.compile(r"^\s*\[(?:eng|english)\b", re.IGNORECASE)
#: image-gallery posts, not chapters ("Magi Craft Meister Ilustrasi Arc ...")
_ILLUSTRATION_RE = re.compile(r"\b(?:ilustrasi|illustration)\b", re.IGNORECASE)
#: explicit machine-translation credit in a chapter header/summary
_MT_RE = re.compile(
    r"diterjemahkan oleh\s*:?\s*(?:\w+\s+)?(?:gugel\w*|google)\b"
    r"|tl(?:ed)?\s*:\s*(?:gugel\w*|google)\b"
    r"|google[\s-]translate|mesin terjemahan|terjemahan mesin"
    r"|machine[\s-]translation|\bmtl\b|fast[\s-]?tl",
    re.IGNORECASE,
)
_MTL_MIN_POSTS = 3
_MTL_MIN_SHARE = 0.2
_VC_TOKEN_RE = re.compile(r"\bv(\d+)c(\d+)\b", re.IGNORECASE)
_VOLUME_WORD_RE = re.compile(r"\bvol(?:ume)?\.?\s*(\d+)\b", re.IGNORECASE)
_ARC_CHAPTER_RE = re.compile(r"(?<![\w-])(\d+)-(\d+)(?![\d-])")
_HASH_NUMBER_RE = re.compile(r"#(\d+)\b")
_DASH_NUMBER_RE = re.compile(r"\s+-\s+(\d+)\b")
_PREFIX_NUMBER_DASH_RE = re.compile(r"^(\D.*?)\s+(\d+)\s*([–—-])")
_TRAILING_NUMBER_RE = re.compile(r"^(\D.*)\s+(\d{1,4})$")
#: heading lines at the top of a chapter body (chapter heading, credits)
_CHAPTER_HEAD_RE = re.compile(r"^\s*(?:chapter|bab|ch\.?|ep\.?)?\s*\d+\s*[-–—:.]", re.IGNORECASE)
_CREDIT_HEAD_RE = re.compile(
    r"^\s*(?:sumber|saos|source|sumur di ladang|holy wellspring|wellspring"
    r"|dipantaw oleh|dipantau oleh|pantawed by|diterjemahkan oleh"
    r"|translated by|tl(?:ed)?\s*:|catatan (?:pemantaw|tl))\b",
    re.IGNORECASE,
)
_SEPARATOR_RE = re.compile(r"^[\s◆◇◈\*=\-─_]+$")
#: site boilerplate paragraphs anywhere in a cleaned body: the admin
#: closing/thanks block, donation begging, the stolen-from watermark,
#: the sponsor strap and similar furniture shared by every post.
_BOILERPLATE_RE = re.compile(
    r"makasih udah (?:mampir|baca)"
    r"|jangan lupa buat (?:ninggalin|tinggalin) jejak"
    r"|jan lupa buat tinggalin jejak"
    r"|dukung kami dengan memberikan|silakan yang mau traktir"
    r"|ngacir ke\s*trakteer|kalo ada kesalahan, koreksi|sampe jumpa lagi"
    r"|this content has stolen from"
    r"|kono bangumi wa goran|suponsaa no teikyou"
    r"|^\s*note\s*:\s*$|^\s*regards\s*:\s*mimin\b|^\s*cttn\s*:|^\s*posted in\b",
    re.IGNORECASE,
)
_NEXT_LINE_RE = re.compile(r"^[\s◆◇◈<>]*next(?:\s+toc)?[\s◆◇◈<>]*$", re.IGNORECASE)
#: index-post field vocabulary (ID + EN), matched at line starts or inline
_FIELD_NAMES = [
    "penulis",
    "author",
    "pengarang",
    "ilustrator",
    "illustrator",
    "artis",
    "artist",
    "genre",
    "genres",
    "tags",
    "tag",
    "sinopsis",
    "synopsis",
    "description",
    "ringkasan",
    "nama alternatif",
    "alternate name(s)",
    "alternate names",
    "alternative titles",
    "alt title(s)",
    "alt titles",
    "tipe",
    "type",
    "status",
    "tahun",
    "year",
    "source",
    "sumber",
    "link",
    "tautan",
    "link raw",
    "daftar isi",
    "table of content",
    "regards",
    "cttn",
    "update",
]
_FIELD_RE = re.compile(r"(?i)^\s*(?:" + "|".join(re.escape(n) for n in _FIELD_NAMES) + r")\s*:")
_FIELD_TERMINATOR_BODY = (
    r"\s+(?:" + "|".join(re.escape(n) for n in _FIELD_NAMES + ["read/baca", "loading"]) + r")\s*:"
)
_SYNOPSIS_NAMES = ["sinopsis", "synopsis", "description", "ringkasan"]
_ALT_NAMES = [
    "nama alternatif",
    "alternate name(s)",
    "alternate names",
    "alternative titles",
    "alt title(s)",
    "alt titles",
]
_STATUS_WORDS = [
    (NovelStatus.completed.value, r"\b(?:tamat|finished|completed?|selesai|end)\b"),
    (NovelStatus.cancelled.value, r"\b(?:dropped|cancelled|canceled|dibatalkan)\b"),
    (NovelStatus.hiatus.value, r"\b(?:hiatus|on hold)\b"),
    (NovelStatus.ongoing.value, r"\b(?:ongoing|berjalan|updating|aktif)\b"),
]
_TITLE_STATUS_RE = re.compile(
    r"\s*(?:\((tamat|finished|dropped|selesai|end|cancelled)\)"
    r"|\[\s*(tamat|finished|dropped|selesai|end|cancelled)\s*\])\s*$",
    re.IGNORECASE,
)
_CJK_RE = re.compile(r"[^\u3040-\u30ff\u3400-\u9fff]+|[\u3040-\u30ff\u3400-\u9fff]+")


def _entry_title(entry: dict[str, Any]) -> str:
    return str((entry.get("title") or {}).get("$t", "") or "").strip()


def _entry_summary(entry: dict[str, Any]) -> str:
    return str((entry.get("summary") or {}).get("$t", "") or "")


def _entry_categories(entry: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for cat in entry.get("category") or []:
        if isinstance(cat, dict):
            term = str(cat.get("term") or "").strip()
            if term:
                out.append(term)
    return out


def _normalize_title(title: str) -> str:
    """Rewrite a chapter title into a form the shared numbering parser
    reads, only when it finds no number. Shapes: ``v5c49`` ->
    ``Volume 5 Chapter 49``; arc-chapter ``10-16`` -> ``chapter 10.16``
    (the site's own decimal style); ``#1`` / ``- 89`` / ``Title 16 - x``
    gain an explicit ``Chapter`` marker."""
    title = title.replace("\ufeff", "")
    # A bare ``- N`` is the chapter number even when a parenthetical
    # cross-reference carries another marker the parser would prefer
    # (``Title - 71 (Manga Ch 53)``): spell it out so the parser sees it.
    m = _DASH_NUMBER_RE.search(title)
    if m and parse_title(title).number != int(m.group(1)):
        new = _DASH_NUMBER_RE.sub(r" Chapter \1", title, count=1)
        if parse_title(new).number == int(m.group(1)):
            return new
    arc = _ARC_CHAPTER_RE.search(title)
    if arc and parse_title(title).number == int(arc.group(1)):
        # Leading arc-chapter titles ("05-12 ...") parse as chapter 5 in
        # the shared parser; rewrite to the site's decimal form instead.
        new = _ARC_CHAPTER_RE.sub(rf"chapter {arc.group(1)}.{arc.group(2)}", title, count=1)
        if parse_title(new).number is not None:
            return new
    if parse_title(title).number is not None:
        return title
    m = _VC_TOKEN_RE.search(title)
    if m:
        new = _VC_TOKEN_RE.sub(f"Volume {m.group(1)} Chapter {m.group(2)}", title, count=1)
        return new
    m = _ARC_CHAPTER_RE.search(title)
    if m:
        # a lone A-B token after the title prefix, e.g. "MCM 10-16 ..."
        new = _ARC_CHAPTER_RE.sub(rf"chapter {m.group(1)}.{m.group(2)}", title, count=1)
        if parse_title(new).number is not None:
            return new
    new = _HASH_NUMBER_RE.sub(r"Chapter \1", title, count=1)
    if parse_title(new).number is not None:
        return new
    new = _DASH_NUMBER_RE.sub(r" Chapter \1", title, count=1)
    if parse_title(new).number is not None:
        return new
    m = _PREFIX_NUMBER_DASH_RE.search(title)
    if m and not re.search(r"\b(?:vol|volume|arc)\s*$", m.group(1), re.IGNORECASE):
        new = _PREFIX_NUMBER_DASH_RE.sub(r"\1 Chapter \2 \3", title, count=1)
        if parse_title(new).number is not None:
            return new
    new = _TRAILING_NUMBER_RE.sub(r"\1 Chapter \2", title, count=1)
    return new


def _volume_of(title: str) -> int | None:
    m = _VC_TOKEN_RE.search(title)
    if m:
        return int(m.group(1))
    m = _VOLUME_WORD_RE.search(title)
    return int(m.group(1)) if m else None


def _title_prefix(title: str) -> str:
    """The novel-title prefix of a chapter title, for alternative titles."""
    text = _VC_TOKEN_RE.sub("", title)
    text = re.sub(
        r"\s+(?:-\s*)?(?:bab|chapter|chap\.?|ch\.?|episode|ep\.?)\b.*$",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\s+-\s*\d+.*$", "", text)
    text = re.sub(r"\s+\d+\s+[-–—].*$", "", text)
    text = re.sub(r"(?<![\w-])\d+-\d+.*$", "", text)
    text = re.sub(r"\s+#\d+.*$", "", text)
    text = re.sub(r"\s+\d{1,4}$", "", text)
    return _clean_title(text)


def _clean_author(value: str) -> str:
    value = re.sub(r"\s*\([^)]*[\u3040-\u30ff\u3400-\u9fff][^)]*\)\s*$", "", value)
    value = re.sub(r"[\s\u3040-\u30ff\u3400-\u9fff]+$", "", value)
    return value.strip(" -–—")


def _flat_field(flat: str, names: list[str]) -> str:
    pattern = re.compile(
        r"(?i)(?:^|\s)(?:"
        + "|".join(re.escape(n) for n in names)
        + r")\s*:\s*(.*?)(?="
        + _FIELD_TERMINATOR_BODY
        + r"|$)"
    )
    m = pattern.search(flat)
    return m.group(1).strip() if m else ""


def _field_block(lines: list[str], names: list[str]) -> list[str]:
    """Value lines of a labelled block: the label may stand alone on its
    line or carry the first value line inline; the block ends at the next
    labelled line."""
    label_re = re.compile(
        r"(?i)^\s*(?:" + "|".join(re.escape(n) for n in names) + r")\s*:?\s*(.*)$"
    )
    for i, line in enumerate(lines):
        m = label_re.match(line)
        if not m:
            continue
        out = [m.group(1).strip()] if m.group(1).strip() else []
        for nxt in lines[i + 1 :]:
            if _FIELD_RE.match(nxt) or re.match(
                r"(?i)^\s*(?:daftar isi|table of content|loading|posted in)\b", nxt
            ):
                break
            out.append(nxt)
        return out
    return []


def _is_mtl_label(mt_count: int, chapter_count: int) -> bool:
    return (
        mt_count >= _MTL_MIN_POSTS
        and chapter_count > 0
        and (mt_count / chapter_count >= _MTL_MIN_SHARE)
    )


class AswTenanCrawler(BloggerLabelTemplate):
    extended_features = True
    auto_novel_extras = False
    can_search = True
    base_url = ["https://asw-tenan.blogspot.com/"]
    language = "id"
    body_selector = (
        "div.entry-text.post-body, div.entry-text, "
        "div.post-body.entry-content, div.post-body, .entry-content"
    )
    excluded_labels = BloggerLabelTemplate.excluded_labels | {"pdf", "oneshot"}

    # -- feed walks ---------------------------------------------------- #

    def _feed_entries(self, label: str | None) -> list[dict[str, Any]]:
        """Summary-feed walk (one label, or all posts), newest first,
        deduped by link. Raises on an incomplete walk so a partial
        catalog is never derived from it."""
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        total = 0
        start = 1
        suffix = f"/-/{quote(label, safe='')}" if label else ""
        for _ in range(_MAX_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/summary{suffix}"
                f"?alt=json&max-results={_FEED_PAGE_SIZE}&start-index={start}"
            )
            feed = data.get("feed", {}) or {}
            if not total:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for entry in batch:
                link = _alt_link(entry)
                if link and link not in seen:
                    seen.add(link)
                    entries.append(entry)
                    new += 1
            start += len(batch)
            if not batch or new == 0 or (total and len(seen) >= total):
                break
        else:
            raise LNException(
                f"Feed walk for {label or 'all posts'} stopped after "
                f"{_MAX_PAGES} pages; enumeration incomplete"
            )
        if total and len(entries) < total:
            raise LNException(f"Feed walk incomplete: {len(entries)} of {total} posts")
        return entries

    def _all_entries(self) -> list[dict[str, Any]]:
        cache = self._cache().setdefault("all_posts", None)
        if cache is None:
            cache = self._feed_entries(None)
            self._cache()["all_posts"] = cache
        return cast(list[dict[str, Any]], cache)

    def _label_stats(self) -> dict[str, dict[str, Any]]:
        """Per-label catalogue facts from one cached all-posts walk:
        the language of the newest chapter summaries, whether any chapter
        summary guesses Indonesian/Malay, and how many chapter summaries
        carry an explicit machine-translation credit."""
        cache = self._cache().setdefault("label_stats", None)
        if cache is not None:
            return cast(dict[str, dict[str, Any]], cache)
        by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for entry in self._all_entries():
            for cat in _entry_categories(entry):
                by_label[cat].append(entry)
        stats: dict[str, dict[str, Any]] = {}
        for label, entries in by_label.items():
            chapters = [e for e in entries if _INDEX_LABEL not in _entry_categories(e)]
            chapters.sort(
                key=lambda e: str((e.get("published") or {}).get("$t", "")),
                reverse=True,
            )
            stats[label] = {
                "language": guess_language(" ".join(_entry_summary(e) for e in chapters[:5])),
                "has_id_or_ms_summary": any(
                    guess_language(_entry_summary(e)) in {"id", "ms"} for e in chapters
                ),
                "mt_count": sum(1 for e in chapters if _MT_RE.search(_entry_summary(e))),
                "chapter_count": len(chapters),
            }
        self._cache()["label_stats"] = stats
        return stats

    # -- catalog ------------------------------------------------------- #

    def list_labels(self) -> list[str]:
        """Template labels minus the English duplicate labels (parallel
        English post sets of novels the site also carries in Indonesian)
        and minus labels systematically credited as machine translation."""
        labels = super().list_labels()
        stats = self._label_stats()
        out: list[str] = []
        for label in labels:
            st = stats.get(label)
            if st and st["language"] == "en" and not st.get("has_id_or_ms_summary"):
                logger.info("Skipping English duplicate label %r", label)
                continue
            if st and _is_mtl_label(st["mt_count"], st["chapter_count"]):
                logger.info("Skipping MTL-labelled novel %r", label)
                continue
            out.append(label)
        return out

    # -- novel --------------------------------------------------------- #

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        label = self.novel_label()
        entries = self._feed_entries(label)
        entries.sort(key=_publish_order)

        index_entry: dict[str, Any] | None = None
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for entry in entries:
            if _INDEX_LABEL in _entry_categories(entry):
                if index_entry is None:
                    index_entry = entry
                continue
            title = _entry_title(entry)
            link = _alt_link(entry)
            if not link or link in seen:
                continue
            seen.add(link)
            if self.skip_title_re.search(title):
                continue
            if _ENG_MARKER_RE.search(title) or _ILLUSTRATION_RE.search(title):
                continue
            if title.lstrip().startswith("[PDF]"):
                continue
            rows.append({"title": title, "url": link, "summary": _entry_summary(entry)})
        if not rows:
            raise LNException(
                f"No Indonesian-text chapters under label {label!r} "
                "(English duplicate or index-only label)"
            )

        # Mixed labels: when the same chapter number exists in the same
        # volume in the label in another language, the English-summary
        # copy is the duplicate.
        by_number: dict[Any, list[int]] = defaultdict(list)
        for i, row in enumerate(rows):
            title = str(row["title"])
            number = parse_title(_normalize_title(title)).number
            if number is not None:
                by_number[(_volume_of(title) or 1, number)].append(i)
        drop: set[int] = set()
        for idxs in by_number.values():
            if len(idxs) < 2:
                continue
            if any(guess_language(rows[i]["summary"]) != "en" for i in idxs):
                drop.update(i for i in idxs if guess_language(rows[i]["summary"]) == "en")
        if drop:
            rows = [r for i, r in enumerate(rows) if i not in drop]
        if not rows:
            raise LNException(f"No Indonesian-text chapters under label {label!r}")

        # A kept set that is purely English (a parallel English label
        # opened directly) reports English; mixed sets keep the site's
        # Indonesian default.
        guesses = [guess_language(str(r["summary"])) for r in rows]
        if guesses.count("en") * 2 > len(guesses) and not any(g in {"id", "ms"} for g in guesses):
            novel.language = "en"

        mt_count = sum(1 for r in rows if _MT_RE.search(r["summary"]))
        if _is_mtl_label(mt_count, len(rows)):
            novel.is_mtl = True

        novel.title = self.label_title(label)

        last_volume = 1
        for i, row in enumerate(rows):
            explicit = _volume_of(row["title"])
            if explicit is not None:
                last_volume = explicit
            row["volume"] = explicit if explicit is not None else last_volume
            row["idx"] = i
        distinct = sorted({r["volume"] for r in rows})
        if len(distinct) >= 2:
            # Within a volume whose every parsed chapter number is
            # integral, number order beats publish order (a same-day
            # batch can publish chapters out of order); otherwise keep
            # publish order for that volume.
            ordered: list[dict[str, Any]] = []
            for vol in distinct:
                vol_rows = [r for r in rows if r["volume"] == vol]
                parsed_rows = []
                all_integral = True
                for r in vol_rows:
                    number = parse_title(_normalize_title(str(r["title"]))).number
                    if number is None or not float(number).is_integer():
                        all_integral = False
                        break
                    parsed_rows.append((number, r))
                if all_integral:
                    parsed_rows.sort(key=lambda pair: (pair[0], pair[1]["idx"]))
                    vol_rows = [r for _, r in parsed_rows]
                ordered.extend(vol_rows)
            rows = ordered
            novel.volumes = [Volume(id=v, title=f"Volume {v}") for v in distinct]
        else:
            for row in rows:
                row["volume"] = 1
            novel.volumes = [Volume(id=1)]

        for row in rows:
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=_normalize_title(row["title"]),
                    url=row["url"],
                    volume=row["volume"],
                )
            )
        self.parse_novel_extras(novel, label, index_entry, rows)

    def parse_novel_extras(
        self,
        novel: Novel,
        label: str,
        index_entry: dict[str, Any] | None = None,
        rows: list[dict[str, Any]] | None = None,
    ) -> None:
        """Cover, author, genres/tags, synopsis, alternative titles, edition
        and status from the novel's index post (the post carrying the
        generic ``Novel`` label), in the site's inconsistent ID/EN layouts."""
        alts: list[str] = []

        def add_alt(text: str) -> None:
            text = _clean_title(text)
            if (
                text
                and text.casefold() != (novel.title or "").casefold()
                and text.casefold() not in {a.casefold() for a in alts}
            ):
                alts.append(text)

        if rows:
            prefixes = Counter(
                p for p in (_title_prefix(str(r["title"])) for r in rows) if len(p.split()) >= 2
            )
            if prefixes:
                add_alt(prefixes.most_common(1)[0][0])
        add_alt(label)

        if index_entry is None:
            if alts:
                novel.alternative_titles = alts
            return

        index_title = _clean_title(_TITLE_STATUS_RE.sub("", _entry_title(index_entry)))
        add_alt(index_title)

        link = _alt_link(index_entry)
        if not link:
            if alts:
                novel.alternative_titles = alts
            return
        soup = self.raw_soup(link)
        for tag in soup.find_all(["script", "style"]):
            tag.decompose()
        body = soup.select_one("div.entry-text") or soup
        lines = [ln.strip() for ln in body.get_text("\n", strip=True).splitlines() if ln.strip()]
        flat = re.sub(r"\s+", " ", body.get_text(" ", strip=True))

        img = body.find("img")
        if img is not None:
            src = str(img.get("src") or img.get("data-src") or "")
            if src and not re.search(r"1x1|spacer|pixel|placeholder", src, re.IGNORECASE):
                cover = self.image_url(img)
                if cover:
                    novel.cover_url = cover

        author = _clean_author(_flat_field(flat, ["penulis", "author", "pengarang"]))
        if (
            author
            and len(author) >= 2
            and author.casefold() not in {"unknown", "n/a", "-", "(-)"}
            and "http" not in author.casefold()
        ):
            novel.author = author

        def tokens(value: str) -> list[str]:
            return [
                tok.strip(" .")
                for tok in value.split(",")
                if tok.strip(" .") and not re.fullmatch(r"\d+(?:[.,]\d+)?", tok.strip())
            ]

        genres = tokens(_flat_field(flat, ["genre", "genres"]))
        if genres:
            novel.genres = genres
        tags = [
            t
            for t in tokens(_flat_field(flat, ["tags", "tag"]))
            if t.casefold() not in {g.casefold() for g in genres}
        ]
        if tags:
            novel.tags = tags
        all_tokens = genres + tags
        if any(
            re.search(r"18\+|\badult\b|\bdewasa\b|\bnsfw\b|\bmature\b", t, re.IGNORECASE)
            for t in all_tokens
        ):
            novel.is_adult = True

        synopsis_lines = _field_block(lines, _SYNOPSIS_NAMES)
        if synopsis_lines:
            # Bilingual index posts print the English synopsis first, then
            # the Indonesian one: when an English-guessing line precedes
            # the first Indonesian-guessing line, keep from there on.
            guesses = [guess_language(ln) for ln in synopsis_lines]
            first_en = next((i for i, g in enumerate(guesses) if g == "en"), None)
            first_id = next((i for i, g in enumerate(guesses) if g in {"id", "ms"}), None)
            if first_en is not None and first_id is not None and first_en < first_id:
                synopsis_lines = synopsis_lines[first_id:]
            synopsis = "\n".join(synopsis_lines).strip()
            if synopsis:
                novel.synopsis = synopsis

        for line in _field_block(lines, _ALT_NAMES):
            for segment in _CJK_RE.findall(line):
                if sum(ch.isalnum() for ch in segment) >= 2:
                    add_alt(segment)

        edition_value = _flat_field(flat, ["tipe", "type"]).casefold()
        if "light novel" in edition_value:
            novel.edition = "Light Novel"
        elif "web novel" in edition_value:
            novel.edition = "Web Novel"

        status: str | None = None
        status_value = _flat_field(flat, ["status"]).casefold()
        for wanted, pattern in _STATUS_WORDS:
            if re.search(pattern, status_value):
                status = wanted
                break
        if status is None:
            m = _TITLE_STATUS_RE.search(_entry_title(index_entry))
            if m:
                marker = (m.group(1) or m.group(2) or "").casefold()
                for wanted, pattern in _STATUS_WORDS:
                    if re.search(pattern, marker):
                        status = wanted
                        break
        if status is not None:
            novel.status = status

        if alts:
            novel.alternative_titles = alts

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        for tag in body.find_all(["script", "style", "iframe", "ins", "form"]):
            tag.decompose()
        html = self.cleaner.extract_contents(body)
        chapter.body = self._clean_body_html(html, chapter)
        return

    def _clean_body_html(self, html: str, chapter: Chapter) -> str:
        """Drop the furniture the cleaner keeps: the repeated cover image,
        chapter heading and source/monitor credit lines at the top, and
        the admin closing block, donation begging, stolen-from watermark,
        sponsor strap and NEXT lines anywhere (trailing image-only
        paragraphs go too)."""
        soup = self.raw_make_soup(html)
        root = soup.body or soup
        novel_title = (getattr(self, "_novel_title", "") or "").casefold()
        chapter_title = (chapter.title or "").casefold()
        title_prefix = _title_prefix(chapter.title or "").casefold()

        def text_of(tag: Any) -> str:
            return re.sub(r"\s+", " ", tag.get_text(" ", strip=True)).strip()

        def img_only(tag: Any) -> bool:
            return tag.find("img") is not None and not text_of(tag)

        def head_boilerplate(tag: Any) -> bool:
            if img_only(tag):
                return True
            text = text_of(tag)
            if not text:
                return True
            folded = text.casefold()
            return bool(
                folded == novel_title
                or folded == chapter_title
                or folded == title_prefix
                or (title_prefix and re.match(rf"^{re.escape(title_prefix)}\s+\d+\b", folded))
                or _CHAPTER_HEAD_RE.match(text)
                or _CREDIT_HEAD_RE.match(text)
                or _SEPARATOR_RE.match(text)
            )

        # Head furniture: drop boilerplate until the first long prose
        # paragraph (a short chapter-subtitle heading may precede the
        # credit lines and is kept).
        for tag in root.find_all("p"):
            text = text_of(tag)
            if head_boilerplate(tag):
                tag.decompose()
                continue
            if len(text) > 160:
                break
        for tag in list(root.find_all("p")):
            text = text_of(tag)
            if _BOILERPLATE_RE.search(text) or _NEXT_LINE_RE.match(text):
                tag.decompose()
        paras = root.find_all("p")
        while paras and (img_only(paras[-1]) or _SEPARATOR_RE.match(text_of(paras[-1]))):
            paras.pop().decompose()

        cleaned = root.decode_contents() if hasattr(root, "decode_contents") else str(root)
        words = re.findall(r"[^\W\d_]+", cleaned, re.UNICODE)
        if len(words) < 20:
            raise LNException(f"Image-only or empty chapter body at {chapter.url}")
        return cleaned
