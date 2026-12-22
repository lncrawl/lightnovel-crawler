"""torablue.blogspot.com (Torablue) — Indonesian and English fan translations,
Blogger, one label per novel.

Catalog (8 labels, each with a ``/p/`` novel page): the label list comes from
one walk of the summary feed, the page of each label from the pages feed by
table-of-contents link overlap (paths compared, so the blogspot.com/.co.id
aliases match). Six novels are Indonesian human translations (Death March,
the Zero Attack Power sword-saint novel, Konyaku Haki, Loner & Juliet,
Famiresuko with 2 chapters, and One Piece Novel A with its single epilogue
post); works the translator dropped or left unfinished stay listed, with
only the chapters posted here. The two English novels (Former Hero Savior,
Reincarnated Onmyouji Streamer) carry the translator's own notes disclosing
MTL-assisted translation in their oldest chapter, so they are filtered out
of search (mixed catalog) and flagged ``is_mtl`` when
opened directly. Detection is generic: a translator note (TLN) mentioning
MTL in a novel's oldest post or on its novel page.

Search builds the catalog on demand because the MTL
filter needs one oldest-chapter fetch per novel; the builder raises on an
incomplete feed walk or an implausibly small result, so a partial catalog
is never stored. ``novel_url`` may be a ``/search/label/`` URL or any post
URL of the site.

Novel pages carry no cover, genre or status field: the title comes from the
page title (without the edition/language suffix), alternative titles from
its headings and ``Alias :`` line, author/translators from the
``Pengarang``/``Ditulis Oleh``/``Penerjemah...`` credit lines, and the
synopsis from the ``Sinopsis :`` block or the opening prose. Status stays
unknown. The novel language (Indonesian or English) is read from the
synopsis text; the class language is ``multi`` because the host serves both.

Chapter post titles carry an all-caps code prefix ("ROS Chapter 49 - ...",
"KH Chapter 1 - ...") that is stripped generically; prologue/epilogue and
the Indonesian "Selingan" interludes are marked by title. Bodies are free
full text (no locked posts sampled); the trailing Prev/TOC/Next nav leaf
and a site-host watermark line are dropped.
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast
import unicodedata
from urllib.parse import unquote_plus, urlparse

from bs4.element import NavigableString

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import _MAX_PAGES, BloggerLabelTemplate, _alt_link

logger = logging.getLogger(__name__)

_FEED_PAGE_SIZE = 150
_CATALOG_KEY = "torablue_novels_v1"

#: a leading all-caps code token before a chapter keyword ("ROS Chapter 49 -",
#: "FHS - Prologue", "OPNA Epilog"): site convention, not a per-novel list
_CODE_PREFIX_RE = re.compile(
    r"^\s*[A-Z]{2,6}(?:\s+|\s*[-–—:]\s*)"
    r"(?=(?i:chapter|chap\.?|ch\.?|episode|ep\.?|prologue|epilogue|epilog)\b)"
)
_PROLOGUE_RE = re.compile(r"^\s*prologue\b", re.IGNORECASE)
_EPILOGUE_RE = re.compile(r"^\s*(?:epilogue|epilog)\b", re.IGNORECASE)
#: Indonesian "interlude" posts are side chapters, not main numbering
_SIDE_RE = re.compile(r"^\s*selingan\b", re.IGNORECASE)
#: translator-note MTL disclosure in a novel's oldest chapter (the note sits
#: in a "{TLN: ...}" block; a site name like vampiraMTL has no word boundary).
#: The Indonesian branches are the disclosure phrases "mesin terjemahan" /
#: "terjemahan mesin" (a bare "mesin" does not match).
_MTL_RE = re.compile(
    r"\bTLN\b.{0,600}?\bMTL\b"
    r"|\b(?:mostly|use|uses|used|using|with)\s+MTL\b|\bMTL as well\b"
    r"|\bmtl[\s-]assisted\b"
    r"|\bmachine[\s-]translat\w*\b|\bai[\s-]translat\w*\b"
    r"|\b(?:mesin[\s-]+terjemahan|terjemahan[\s-]+mesin)\b",
    re.IGNORECASE | re.DOTALL,
)
#: a leaf holding nothing but chapter navigation ("Prev | TOC | Next")
_NAV_LEAF_RE = re.compile(
    r"(?:prev|previous|toc|next|table of contents)"
    r"(?:[\s|]+(?:prev|previous|toc|next|table of contents))*[\s|]*",
    re.IGNORECASE,
)
#: page-title edition/language suffix ("... Web Novel Bahasa Indonesia")
_TITLE_SUFFIX_RE = re.compile(r"\s+(?:web|light)\s+novel(?:\s+bahasa\s+\w+)?\s*$", re.IGNORECASE)
#: a table-of-contents line that ends the synopsis prose of a novel page
_TOC_LINE_RE = re.compile(
    r"^(?:table of contents|toc)\b"
    r"|^(?:chapter|chap\.?|ch\.?|bab)\s*\d"
    r"|^\d+-\d+\.|^\d+\.\s"
    r"|^(?:selingan|prologue|epilogue|epilog)\b"
    r"|^volume\s+\d+$",
    re.IGNORECASE,
)
_AUTHOR_LABELS = {"pengarang", "author", "penulis", "ditulis oleh"}
_SKIP_LABELS = {"ilustrator", "illustrator", "dibuat oleh"}
_SYNOPSIS_LABELS = {"sinopsis", "synopsis"}
_ID_WORDS = frozenset(
    [
        "yang",
        "dan",
        "di",
        "ke",
        "dari",
        "untuk",
        "adalah",
        "dengan",
        "ini",
        "itu",
        "tidak",
        "akan",
        "seorang",
        "telah",
        "juga",
        "pada",
        "saat",
        "hidup",
        "dalam",
        "oleh",
        "karena",
        "ketika",
        "menjadi",
        "para",
    ]
)
_EN_WORDS = frozenset(
    [
        "the",
        "and",
        "was",
        "were",
        "his",
        "her",
        "he",
        "she",
        "is",
        "are",
        "with",
        "from",
        "that",
        "this",
        "have",
        "had",
    ]
)


def _entry_title(entry: dict[str, Any]) -> str:
    return str((entry.get("title") or {}).get("$t", "") or "").strip()


def _entry_categories(entry: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for cat in entry.get("category") or []:
        if isinstance(cat, dict):
            term = str(cat.get("term") or "").strip()
            if term:
                out.append(term)
    return out


def _path(url: str | None) -> str:
    return urlparse(url).path if url else ""


def _clean_page_title(title: str) -> str:
    text = re.sub(r"\s+", " ", title or "").strip(" -–—:|~")
    return _TITLE_SUFFIX_RE.sub("", text).strip(" -–—:|~")


def _detect_language(text: str) -> str | None:
    """Indonesian vs English by stopword score over the synopsis prose."""
    decomposed = unicodedata.normalize("NFKD", (text or "").casefold())
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    words = re.findall(r"[a-z]+", plain)
    if not words:
        return None
    id_score = sum(w in _ID_WORDS for w in words)
    en_score = sum(w in _EN_WORDS for w in words)
    if id_score == en_score:
        return None
    return "id" if id_score > en_score else "en"


class TorablueCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://torablue.blogspot.com/"]
    language = "multi"
    locked_re = re.compile(
        r"Get instant access to all chapters|This chapter is locked"
        r"|login to buy access|buy access to this (?:chapter|content)"
        r"|unlock (?:this|the) chapter|insufficient coins?",
        re.IGNORECASE,
    )

    # -- feed walks ---------------------------------------------------- #

    def _all_entries(self) -> list[dict[str, Any]]:
        """One walk of the summary feed (all posts, newest first). Raises
        on an incomplete walk so no partial view is ever treated as whole."""
        cache = self._cache().setdefault("all_entries", None)
        if cache is not None:
            return cast(list[dict[str, Any]], cache)
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        total = 0
        start = 1
        for _ in range(_MAX_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/summary"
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
            raise LNException("Torablue post walk stopped early; incomplete")
        if total and len(entries) < total:
            raise LNException(f"Torablue post walk incomplete: {len(entries)} of {total} posts")
        self._cache()["all_entries"] = entries
        return entries

    def _label_entries(self, label: str) -> list[dict[str, Any]]:
        return [e for e in self._all_entries() if label in _entry_categories(e)]

    def _page_data(self) -> dict[str, dict[str, Any]]:
        """Static pages feed: slug -> {title, content, post paths linked}."""
        cache = self._cache().setdefault("page_data", None)
        if cache is not None:
            return cast(dict[str, dict[str, Any]], cache)
        data = self.scraper.get_json(f"{self.home_url}feeds/pages/default?alt=json&max-results=500")
        pages: dict[str, dict[str, Any]] = {}
        for entry in data.get("feed", {}).get("entry") or []:
            link = _alt_link(entry) or ""
            if "/p/" not in link:
                continue
            slug = link.rsplit("/p/", 1)[-1]
            content = str((entry.get("content") or {}).get("$t", "") or "")
            soup = self.raw_make_soup(content)
            paths = {
                urlparse(str(a["href"])).path
                for a in soup.select("a[href]")
                if str(a["href"]).startswith("http")
            }
            pages[slug] = {
                "title": str((entry.get("title") or {}).get("$t", "") or "").strip(),
                "content": content,
                "paths": paths,
            }
        self._cache()["page_data"] = pages
        return pages

    def _novel_page(self, label: str) -> tuple[str, dict[str, Any]] | tuple[None, None]:
        """The novel page whose table of contents links most of this
        label's posts (paths compared, host alias agnostic)."""
        cache = self._cache().setdefault("label_pages", {})
        if label in cache:
            cached: tuple[str, dict[str, Any]] | tuple[None, None] = cache[label]
            return cached
        own = {_path(_alt_link(e)) for e in self._label_entries(label)}
        best_slug: str | None = None
        best_overlap = 0
        for slug, page in self._page_data().items():
            overlap = len(own & page["paths"])
            if overlap > best_overlap:
                best_slug, best_overlap = slug, overlap
        result: tuple[str, dict[str, Any]] | tuple[None, None] = (
            (best_slug, self._page_data()[best_slug]) if best_slug is not None else (None, None)
        )
        cache[label] = result
        return result

    def label_title(self, label: str) -> str:
        titles = self._cache()["titles"]
        if label in titles:
            return cast(str, titles[label])
        _slug, page = self._novel_page(label)
        title = _clean_page_title(page["title"]) if page else ""
        if not title:
            logger.warning("No novel page for label %s; using the label", label)
            title = label
        titles[label] = title
        return title

    # -- MTL filter ------------------------------------------------------ #

    def _discloses_mtl(self, url: str) -> bool:
        """True when the post at ``url`` carries a translator note
        disclosing MTL-assisted translation."""
        soup = self.raw_soup(url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No post body at {url}")
        text = body.get_text(" ", strip=True)
        return bool(_MTL_RE.search(text))

    def _page_discloses_mtl(self, page: dict[str, Any]) -> bool:
        """True when a matched novel page's full text discloses MTL."""
        text = self.raw_make_soup(str(page["content"])).get_text(" ", strip=True)
        return bool(_MTL_RE.search(text))

    # -- catalog ------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, str]]:
        """One row per non-MTL novel: labels from the summary-feed walk,
        titles from the matched novel pages. A novel whose novel page or
        oldest post discloses MTL is left out (and logged). Raises on an implausibly
        small result, so a partial catalog is never stored."""
        entries = self._all_entries()
        if len(entries) < 5:
            raise LNException(f"Torablue post walk implausibly small: {len(entries)} posts")
        by_label: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            for cat in _entry_categories(entry):
                if cat.lower() not in self.excluded_labels:
                    by_label.setdefault(cat, []).append(entry)
        rows: list[dict[str, str]] = []
        ordered = sorted(
            by_label.items(),
            key=lambda kv: min(str((e.get("published") or {}).get("$t", "")) for e in kv[1]),
        )
        for label, label_entries in ordered:
            oldest = min(
                label_entries,
                key=lambda e: str((e.get("published") or {}).get("$t", "")),
            )
            oldest_link = _alt_link(oldest)
            _slug, page = self._novel_page(label)
            if (page is not None and self._page_discloses_mtl(page)) or (
                oldest_link and self._discloses_mtl(oldest_link)
            ):
                logger.info(
                    "Skipping MTL-disclosed novel %r (oldest post %s)",
                    label,
                    oldest_link,
                )
                continue
            rows.append(
                {
                    "title": self.label_title(label),
                    "url": self.label_url(label),
                    "label": label,
                }
            )
        if len(rows) < 5:
            raise LNException(f"Torablue catalog implausibly small: {len(rows)} novels; not stored")
        return rows

    def _catalog(self, build: bool = False) -> list[dict[str, str]]:
        return self._build_catalog()

    def search(self, query: str) -> list[SearchResult]:
        """Cache only: a cold search must not walk feeds or fetch chapters."""
        words = query.lower().split()
        if not words:
            return []
        return [
            SearchResult(title=rec["title"], url=rec["url"])
            for rec in self._catalog()
            if all(word in f"{rec.get('label', '')} {rec['title']}".lower() for word in words)
        ][:50]

    # -- novel ------------------------------------------------------------- #

    def novel_label(self, url: str = "") -> str:
        target_url = url or self.novel_url
        match = re.search(r"/search/label/([^/?#]+)", target_url)
        if match:
            return unquote_plus(match.group(1))
        # A post URL: resolve it through the summary-feed walk (one label
        # per post on this site).
        target = _path(re.split(r"[?#]", target_url, maxsplit=1)[0])
        for entry in self._all_entries():
            if _path(_alt_link(entry)) == target:
                cats = [
                    c for c in _entry_categories(entry) if c.lower() not in self.excluded_labels
                ]
                if cats:
                    return cats[0]
                break
        raise LNException(
            f"Expected a /search/label/<label> or a post URL of this site: {target_url}"
        )

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        for chapter in novel.chapters:
            title = _CODE_PREFIX_RE.sub("", chapter.title or "").strip()
            chapter.title = re.sub(r"\s+", " ", title).strip(" -–—:|")
            if _PROLOGUE_RE.match(chapter.title):
                chapter.update(kind="prologue")
            elif _EPILOGUE_RE.match(chapter.title):
                chapter.update(kind="epilogue")
            elif _SIDE_RE.match(chapter.title):
                chapter.update(kind="side")
        novel.status = NovelStatus.unknown.value

        _slug, page = self._novel_page(label)
        if page is not None:
            self._parse_novel_page(novel, page)
        else:
            logger.warning("No novel page for label %s; extras unavailable", label)

        # An MTL-disclosed novel opened directly stays readable but is
        # flagged; the disclosure sits on the novel page or in the
        # translator's note in the oldest chapter.
        try:
            if (page is not None and self._page_discloses_mtl(page)) or (
                novel.chapters and self._discloses_mtl(novel.chapters[0].url)
            ):
                novel.is_mtl = True
        except Exception as e:  # noqa: BLE001 -- MTL flag is optional metadata
            logger.warning("MTL check unavailable for %s: %s", label, e)

    def _parse_novel_page(self, novel: Novel, page: dict[str, Any]) -> None:
        """Title alternatives, author, translators, synopsis and language
        from the novel page blocks (headings, credit lines, prose)."""
        soup = self.raw_make_soup(str(page["content"]))
        title = _clean_page_title(str(page["title"]))
        if title:
            novel.title = title

        alt_titles: list[str] = []
        synopsis: list[str] = []
        in_synopsis = False
        collecting = False
        stopped = False
        # Leaf text blocks in document order: strings grouped by their
        # nearest heading/paragraph/div ancestor, <br> starts a new block,
        # and bare text between elements (the Loner & Juliet synopsis)
        # becomes blocks of their own.
        blocks: list[tuple[str, str]] = []
        buf_tag = ""
        buf_parent: Any = None
        buf_parts: list[str] = []

        def flush() -> None:
            nonlocal buf_tag, buf_parent, buf_parts
            text = re.sub(r"\s+", " ", " ".join(buf_parts)).strip()
            if text:
                blocks.append((buf_tag, text))
            buf_tag, buf_parent, buf_parts = "", None, []

        for node in soup.descendants:
            if isinstance(node, NavigableString):
                text = re.sub(r"\s+", " ", str(node)).strip()
                if not text:
                    continue
                parent = node.parent
                while parent is not None and parent.name not in {
                    "h1",
                    "h2",
                    "h3",
                    "p",
                    "div",
                    "script",
                    "style",
                }:
                    parent = parent.parent
                if parent is not None and parent.name in {"script", "style"}:
                    continue
                tag = parent.name if parent is not None else "text"
                if buf_parts and parent is not buf_parent:
                    flush()
                buf_tag, buf_parent = tag, parent
                buf_parts.append(text)
            elif getattr(node, "name", None) == "br":
                flush()
        flush()
        for name_tag, text in blocks:
            if stopped:
                continue
            if name_tag in {"h1", "h2", "h3"}:
                cleaned = _clean_page_title(text)
                if (
                    cleaned
                    and cleaned != title
                    and cleaned not in alt_titles
                    and not _TOC_LINE_RE.match(cleaned)
                ):
                    alt_titles.append(cleaned)
                continue
            field = re.match(r"^([^:]{2,40}?)\s*:\s*(.*)$", text)
            if field:
                name = field.group(1).strip().casefold()
                value = field.group(2).strip()
                if name in _SYNOPSIS_LABELS:
                    in_synopsis = True
                    collecting = True
                    continue
                if name == "alias":
                    alias = re.sub(r"\s*\([^)]*\)\s*$", "", value).strip()
                    alias = _clean_page_title(alias)
                    if alias and alias != title and alias not in alt_titles:
                        alt_titles.append(alias)
                    stopped = True
                    continue
                if name in _AUTHOR_LABELS:
                    if value and not novel.author:
                        novel.author = value
                    continue
                if name.startswith("penerjemah") or name in {
                    "translator",
                    "translators",
                }:
                    if value:
                        novel.translators = [value]
                    continue
                if name in _SKIP_LABELS:
                    continue
                if name == "raw" or name == "karya asli" or name.startswith("terjemahan"):
                    stopped = True
                    continue
            if _TOC_LINE_RE.match(text):
                stopped = True
                continue
            if in_synopsis or collecting or len(text.split()) >= 4:
                collecting = True
                synopsis.append(text)
        if alt_titles:
            novel.alternative_titles = alt_titles
        if synopsis:
            novel.synopsis = "\n\n".join(synopsis)
            language = _detect_language(novel.synopsis)
            if language:
                novel.language = language

    # -- chapter ----------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        for tag in body.find_all(["script", "style", "iframe", "ins", "form"]):
            tag.decompose()
        text = body.get_text(" ", strip=True)
        if self.locked_re and self.locked_re.search(text):
            raise LNException(f"Locked chapter: {chapter.url}")
        # An image-only body is a comic chapter, not a novel chapter.
        if len(text.split()) < 150 and len(body.find_all("img")) >= 10:
            raise LNException(f"Image-only chapter: {chapter.url}")
        host = urlparse(self.home_url).hostname or ""
        host_variants = {host, host.replace("blogspot.com", "blogspot.co.id")}
        for el in list(body.find_all(["p", "div", "span"])):
            if getattr(el, "decomposed", False) or el.find(["p", "div", "span"]):
                continue
            leaf = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if len(leaf) <= 80 and leaf and (_NAV_LEAF_RE.fullmatch(leaf) or leaf in host_variants):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return
