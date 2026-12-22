"""RubyMaybe Translations (rubymaybetranslations.com) — self-hosted WordPress,
human translations of Korean novels by Miss Ruby (translator/editor credits on
the pages; no machine-translation declaration anywhere on the site).

Route: the site menu. The Completed/Ongoing/Teasers groups list one table-of-
contents page per novel; the TOC page carries the metadata block (author,
translator, status, synopsis in varying formats) and the chapter links in
reading order. Chapters are posts or pages (older chapters split in two posts
marked "part 1 | part 2" on the TOC — merged here by following the part
sequence in the page titles). ``[BOOK n]`` / ``VOLUME n`` TOC headings become
volumes. Every chapter sampled is public full text; the Patreon is support
only, no chapter is locked.

Measured 2026-12-15: 7 novels in the menu (Lucia, You've Got The Wrong House
Villain, Forget My Husband, Emilone's Temptation Labyrinth, Honey I'm Going
on Strike, and the Volcanic Age / BCGA teasers).
"""

from __future__ import annotations

from contextlib import contextmanager
from html import unescape
import logging
import re
from typing import Any, Iterator
from urllib.parse import quote, quote_plus, urlencode, urlparse

from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
    Volume,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


@contextmanager
def best_effort(what: str, *, level: int = logging.DEBUG) -> Iterator[None]:
    try:
        yield
    except Exception as e:
        logger.log(level, "%s: %s", what, e, exc_info=level <= logging.DEBUG)


def squash_html_text(text: str | None) -> str:
    """Decode HTML entities, then collapse every whitespace run to one space."""
    return " ".join(unescape(text or "").split())


def _chapter_key(url: str) -> str:
    parsed = urlparse(url or "")
    key = parsed.path.rstrip("/") or "/"
    if parsed.query:
        params = sorted(
            (part.split("=", 1)[0], part.split("=", 1)[1] if "=" in part else "")
            for part in parsed.query.split("&")
            if part
        )
        if params:
            key += "?" + urlencode(params)
    return key


_NON_NOVEL = re.compile(r"^(?:support|donate|recommendations?|extra chapters)\b", re.IGNORECASE)
_TOC_START = re.compile(
    r"^(?:table of contents?\b.*|VOLUME\s+\d+\s*:?|\[BOOK\s+\d+\]\s*.*)$", re.IGNORECASE
)
_BOOK_HEAD = re.compile(r"\[BOOK\s+(\d+)\]", re.IGNORECASE)
_VOLUME_HEAD = re.compile(r"^VOLUME\s+(\d+)\s*:?$", re.IGNORECASE)
_CHAPTER_START = re.compile(
    r"^(?:chapter|prologue|epilogue|side[- ]story|extra(?:\s+chapter)?|interlude|afterword|finale)\b",
    re.IGNORECASE,
)
_PART_ANCHOR = re.compile(r"^(?:part\s*\d+|full|\d+(?:\.\d+)?)$", re.IGNORECASE)
_LABEL = re.compile(
    r"((?:Chapter|Episode)\s*\d+(?:\.\d+)?(?:\s*[:\-–—]\s*[^|\n]{0,60})?"
    r"|Prologue|Epilogue|Side[- ]story\s*\d*|Extra(?:\s*Chapter)?\s*\d*)\s*:?\s*$",
    re.IGNORECASE,
)
_KNOWN_AS = re.compile(r"^Also Known as\s+(.+?)\.?$", re.IGNORECASE)
_KOREAN_TITLE = re.compile(r"^Korean Novel:\s*.+$", re.IGNORECASE)
_AUTHOR_LABEL = re.compile(r"^Author:\s*$", re.IGNORECASE)
_BYLINE = re.compile(r"^By:\s*(.+?)\.?$", re.IGNORECASE)
_TRANSLATOR_LABEL = re.compile(r"^Translator:\s*$", re.IGNORECASE)
_STATUS_LABEL = re.compile(r"^Status:\s*(.*)$", re.IGNORECASE)
_SYNOPSIS_HEAD = re.compile(r"^Synopsis\s*:?$", re.IGNORECASE)
_META_SKIP = re.compile(r"^(?:\[.*\]|\{Click[^}]*\}|\*\*\*|Korean Novel:.*)$", re.IGNORECASE)
_NATIVE_LINE = re.compile(r"^[^\x00-\x7F]+$")
_LEAD_NAV = re.compile(
    r"^(?:previous|prev|index|next|table of contents?|home|toc|\||<|>|-|–|\s)+$",
    re.IGNORECASE,
)
_CREDIT = re.compile(
    r"^(?:translated by|edited by|translator:|editor:|proofread by)\b", re.IGNORECASE
)
_PART_TITLE = re.compile(
    r"^(.*?)\s*(?:\[part\s*(\d+)\]|\(\s*part\s*(\d+)\s*\)|\(\s*(\d+)\s*\))\s*(?:–.*)?$",
    re.IGNORECASE,
)
_DECIMAL_PART = re.compile(r"^(.*?Chapter\s*\d+)\.(\d+)\s*(?:–.*)?$", re.IGNORECASE)
_CHAPTER_NUMBER = re.compile(r"(?:Chapter|Episode)\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_SITE_SUFFIX = re.compile(r"\s*–\s*RubyMaybe\s*$", re.IGNORECASE)
_TOC_TITLE = re.compile(r"^Table of Contents?\s*\[([^\]]+)\]", re.IGNORECASE)
_BRACKET_TAIL = re.compile(r"\s*\[([^\]]+)\]\s*$")
_SYNOPSIS_AUTHOR = re.compile(r"^Author\s*:\s*(.+)$", re.IGNORECASE)
_KOREAN_TAG = re.compile(r"\s*\[Korean Novel\]\s*$", re.IGNORECASE)
# WordPress record titles on this site carry the chapter number in three
# shapes: "HGOS – Chapter 15", "Forget … [Chapter 24]" / "FMH [98]", and
# "Lucia Chapter 89 [part 1]".
_TITLE_PATTERNS = (
    re.compile(r"^(.*?)\s*\[Chapter\s*(\d+(?:\.\d+)?)\]\s*(?:\[[^\]]*\])?\s*$", re.IGNORECASE),
    re.compile(r"^(.*?)\s*\[(\d+(?:\.\d+)?)\]\s*$", re.IGNORECASE),
    re.compile(r"^(.*?)\s*[–—-]\s*Chapter\s*(\d+(?:\.\d+)?)\b.*$", re.IGNORECASE),
    re.compile(r"^(.*?)\s+Chapter\s*(\d+(?:\.\d+)?)\b.*$", re.IGNORECASE),
)


def _is_boiler_lead(text: str) -> bool:
    return bool(text) and (bool(_LEAD_NAV.match(text)) or bool(_CREDIT.match(text)))


def _part_of(title: str) -> tuple[str, int] | None:
    m = _DECIMAL_PART.match(title)
    if m:
        return squash_html_text(m.group(1)), int(m.group(2))
    m = _PART_TITLE.match(title)
    if not m:
        return None
    part = m.group(2) or m.group(3) or m.group(4)
    if part is None:
        return None
    return squash_html_text(m.group(1)), int(part)


def _number_of(title: str) -> float | None:
    m = _CHAPTER_NUMBER.search(title or "")
    return float(m.group(1)) if m else None


def _title_base_number(title: str) -> tuple[str, float | None]:
    """Split a WordPress record title into (series base, chapter number)."""
    text = _SITE_SUFFIX.sub("", squash_html_text(title))
    for pattern in _TITLE_PATTERNS:
        m = pattern.match(text)
        if m:
            base = squash_html_text(m.group(1)).rstrip(" :–—-").strip()
            return base, float(m.group(2))
    return text, _number_of(text)


def _slug_of(url: str) -> str:
    parts = [p for p in urlparse(url or "").path.split("/") if p]
    return parts[-1] if parts else ""


class RubyMaybeTranslationsCrawler(CrawlerTemplate):
    base_url = ["https://rubymaybetranslations.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._novels_cache: list[tuple[str, str]] | None = None
        self._chapter_page_cache: dict[str, tuple[str, str | None, str, str | None]] = {}

    def _get_soup(self, url: str, **kwargs: Any) -> BeautifulSoup:
        ps = self.scraper.get_soup(url, **kwargs)
        root = ps.root
        if isinstance(root, BeautifulSoup):
            return root
        raise LNException(f"Could not parse page: {url}")

    # -- catalog (site menu) ------------------------------------------------ #

    def _novels(self) -> list[tuple[str, str]]:
        if self._novels_cache is None:
            soup = self._get_soup(self.base_url[0])
            found: dict[str, str] = {}
            for li in soup.select("li.menu-item-has-children"):
                for ul in li.find_all("ul", class_="sub-menu"):
                    for a in ul.find_all("a", href=True):
                        url = str(a.get("href") or "")
                        title = squash_html_text(a.get_text(" ", strip=True))
                        if not url or url.startswith("#") or not title:
                            continue
                        if _NON_NOVEL.match(title):
                            continue
                        found.setdefault(url.rstrip("/"), title)
            self._novels_cache = list(found.items())
        return [(title, url) for url, title in self._novels_cache]

    def _result(self, title: str, url: str) -> SearchResult:
        return SearchResult(title=title, url=url)

    def search(self, query: str) -> list[SearchResult]:
        # The site's own search returns hundreds of chapter pages before the
        # TOC pages; the menu catalog is seven novels, matched here by title.
        if not query.strip():
            return []
        needle = query.strip().lower()
        return [
            self._result(title, url) for title, url in self._novels() if needle in title.lower()
        ][:50]

    # -- TOC page parsing --------------------------------------------------- #

    @staticmethod
    def _is_author_box(tag: Tag) -> bool:
        classes = [str(c) for c in tag.get("class") or []]
        if any(c.startswith("abh") for c in classes):
            return True
        return str(tag.get("id") or "").startswith("abh")

    def _tokens(self, root: Tag) -> list[tuple[str, Any]]:
        """Flatten to (kind, value) tokens: text strings and <a> tags, stopping
        at the author box that trails the entry content."""
        out: list[tuple[str, Any]] = []

        def walk(node: Tag) -> bool:
            for child in node.children:
                if isinstance(child, Tag):
                    if child.name == "a":
                        out.append(("a", child))
                    elif child.name in ("script", "style"):
                        continue
                    elif self._is_author_box(child) or not walk(child):
                        return False
                elif isinstance(child, NavigableString) and str(child).strip():
                    out.append(("t", str(child)))
            return True

        walk(root)
        return out

    def _parse_toc(self, soup: BeautifulSoup) -> dict[str, Any]:
        container = soup.select_one(".entry-content") or soup.body or soup
        header_lines: list[str] = []
        volumes: list[Volume] = []
        chapters: list[Chapter] = []
        in_toc = False
        buffer = ""
        current_volume: int | None = None
        synopsis_url: str | None = None

        def add_chapter(title: str, url: str) -> Chapter:
            chapter = Chapter(id=len(chapters) + 1, url=url, title=title, volume=current_volume)
            low = title.lower()
            if low.startswith("prologue"):
                chapter.update(kind="prologue")
            elif low.startswith("epilogue"):
                chapter.update(kind="epilogue")
            elif low.startswith(("side-story", "side story")):
                chapter.update(kind="side")
            chapters.append(chapter)
            return chapter

        open_chapter: Chapter | None = None
        open_label = ""
        for kind, value in self._tokens(container):
            if kind == "t":
                text = str(value)
                if not in_toc:
                    for raw_line in text.splitlines():
                        line = raw_line.strip()
                        if not line:
                            continue
                        if _TOC_START.match(line):
                            in_toc = True
                            break
                        header_lines.append(line)
                    if not in_toc:
                        buffer += text
                        continue
                buffer += text
                for vm in _BOOK_HEAD.finditer(text):
                    current_volume = len(volumes) + 1
                    volumes.append(Volume(id=current_volume, title=f"Book {vm.group(1)}"))
                    open_chapter = None
                for raw_line in text.splitlines():
                    vol_match = _VOLUME_HEAD.match(raw_line.strip())
                    if vol_match:
                        current_volume = len(volumes) + 1
                        volumes.append(
                            Volume(id=current_volume, title=f"Volume {vol_match.group(1)}")
                        )
                        open_chapter = None
                continue
            anchor: Tag = value
            href = str(anchor.get("href") or "")
            text = squash_html_text(anchor.get_text(" ", strip=True))
            if (
                synopsis_url is None
                and text.lower() == "synopsis"
                and href
                and not href.startswith("#")
                and urlparse(href).netloc in ("", urlparse(self.base_url[0]).netloc)
            ):
                synopsis_url = href
            if not in_toc:
                if not (_CHAPTER_START.match(text) or _PART_ANCHOR.match(text)):
                    continue
                in_toc = True
            if (
                not href
                or href.startswith("#")
                or urlparse(href).netloc not in ("", urlparse(self.base_url[0]).netloc)
                or href.rstrip("/") == self.novel_url.rstrip("/")
            ):
                buffer = ""
                continue
            if _CHAPTER_START.match(text):
                add_chapter(text, href)
                open_chapter = chapters[-1]
                open_label = text
            elif _PART_ANCHOR.match(text):
                label_matches = list(_LABEL.finditer(buffer))
                label_match = label_matches[-1] if label_matches else None
                label = squash_html_text(label_match.group(1)).rstrip(": ") if label_match else ""
                if open_chapter is not None and label and label.lower() == open_label.lower():
                    continue  # further part of the open chapter; merged at download
                if open_chapter is not None and not label:
                    continue
                if label:
                    add_chapter(label, href)
                    open_chapter = chapters[-1]
                    open_label = label
                # No label in the buffer: not a TOC chapter anchor, skip it.
            buffer = ""
        return {
            "header": header_lines,
            "volumes": volumes,
            "chapters": chapters,
            "synopsis_url": synopsis_url,
        }

    def _apply_header(self, novel: Novel, lines: list[str], soup: BeautifulSoup) -> None:
        joined = "\n".join(lines)
        m = re.search(r"^Author:\s*\n\s*([^\n\[]+)", joined, re.MULTILINE)
        if m:
            novel.author = squash_html_text(m.group(1))
        else:
            for line in lines:
                bm = _BYLINE.match(line)
                if bm:
                    novel.author = squash_html_text(bm.group(1))
                    break
        m = re.search(r"^Translator:\s*\n\s*([^\n\[]+)", joined, re.MULTILINE)
        if m:
            novel.translators = [squash_html_text(m.group(1))]
        status = ""
        for i, line in enumerate(lines):
            sm = _STATUS_LABEL.match(line)
            if sm:
                status = sm.group(1).strip()
                if not status and i + 1 < len(lines):
                    status = lines[i + 1].strip()
                break
        if status:
            low = status.lower()
            if "complet" in low:
                novel.status = NovelStatus.completed.value
            elif "ongoing" in low:
                novel.status = NovelStatus.ongoing.value
        alt: list[str] = []
        for line in lines:
            km = _KNOWN_AS.match(line)
            if km:
                alt.append(squash_html_text(km.group(1)))
        for i, line in enumerate(lines):
            if _KOREAN_TITLE.match(line) and i + 1 < len(lines):
                nxt = lines[i + 1]
                if _NATIVE_LINE.match(nxt):
                    alt.append(nxt)
        # Synopsis: lines after the metadata labels, minus metadata lines.
        syn: list[str] = []
        in_syn = False
        skip_next_value = False
        for line in lines:
            status_match = _STATUS_LABEL.match(line)
            if _SYNOPSIS_HEAD.match(line) or status_match:
                in_syn = True
                skip_next_value = status_match is not None and not status_match.group(1).strip()
                continue
            if not in_syn:
                continue
            if skip_next_value:
                skip_next_value = False
                continue
            if (
                _AUTHOR_LABEL.match(line)
                or _TRANSLATOR_LABEL.match(line)
                or _KNOWN_AS.match(line)
                or _KOREAN_TITLE.match(line)
                or _META_SKIP.match(line)
                or _NATIVE_LINE.match(line)
            ):
                continue
            syn.append(line)
        text = "\n".join(syn).strip()
        if text:
            novel.synopsis = text
        if alt:
            novel.alternative_titles = alt
        # Title from the page <title>.
        raw_title = _SITE_SUFFIX.sub(
            "",
            squash_html_text(soup.title.get_text(" ", strip=True) if soup.title else ""),
        )
        tm = _TOC_TITLE.match(raw_title)
        if tm:
            title = squash_html_text(tm.group(1))
        else:
            bm = _BRACKET_TAIL.search(raw_title)
            if bm and _NATIVE_LINE.match(bm.group(1).strip()):
                alt_title = bm.group(1).strip()
                title = squash_html_text(_BRACKET_TAIL.sub("", raw_title))
                if alt_title not in (novel.alternative_titles or []):
                    novel.alternative_titles = [
                        *(novel.alternative_titles or []),
                        alt_title,
                    ]
            else:
                title = raw_title
        if title:
            novel.title = title

    def _parse_synopsis_page(self, soup: BeautifulSoup) -> tuple[str, str]:
        """(author, synopsis) from a standalone synopsis page: its paragraphs
        before the TABLE OF CONTENT link (the author line is the first)."""
        container = soup.select_one(".entry-content") or soup.body or soup
        author = ""
        paras: list[str] = []
        for p in container.find_all("p"):
            if any(self._is_author_box(parent) for parent in p.parents):
                continue
            if any(
                squash_html_text(a.get_text(" ", strip=True)).lower() == "table of content"
                for a in p.find_all("a", href=True)
            ):
                break
            text = squash_html_text(p.get_text(" ", strip=True))
            if not text:
                continue
            m = _SYNOPSIS_AUTHOR.match(text)
            if m:
                if not author:
                    author = squash_html_text(_KOREAN_TAG.sub("", m.group(1)))
                continue
            if _META_SKIP.match(text) or _AUTHOR_LABEL.match(text) or _TRANSLATOR_LABEL.match(text):
                continue
            paras.append(text)
        return author, "\n".join(paras)

    # -- novel --------------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        soup = self._get_soup(novel.url)
        parsed = self._parse_toc(soup)
        self._apply_header(novel, parsed["header"], soup)
        if parsed.get("synopsis_url") and (not novel.author or not novel.synopsis):
            # The TOC links out to a synopsis page instead of carrying the
            # blurb itself (one GET, only while a field is still empty).
            syn_author, syn_text = "", ""
            with best_effort(
                f"Could not fetch synopsis page {parsed['synopsis_url']}",
                level=logging.WARNING,
            ):
                syn_author, syn_text = self._parse_synopsis_page(
                    self._get_soup(str(parsed["synopsis_url"]))
                )
            if syn_author and not novel.author:
                novel.author = syn_author
            if syn_text and not novel.synopsis:
                novel.synopsis = syn_text
        if not novel.title:
            by_url = {u.rstrip("/"): t for t, u in self._novels()}
            novel.title = by_url.get(novel.url.rstrip("/"), "")
        container = soup.select_one(".entry-content") or soup.body or soup
        novel.cover_url = self._cover_from(container, soup) or ""
        chapters: list[Chapter] = self._resolve_duplicate_urls(parsed["chapters"], novel.title)
        volumes: list[Volume] = parsed["volumes"]
        if volumes:
            if chapters and chapters[0].volume is None:
                for ch in chapters:
                    if ch.volume is None:
                        ch.volume = 1
            used = {ch.volume for ch in chapters}
            kept = [v for v in volumes if v.id in used]
            remap = {v.id: i + 1 for i, v in enumerate(kept)}
            for v in kept:
                v.id = remap[v.id]
            for ch in chapters:
                if ch.volume in remap:
                    ch.volume = remap[ch.volume]
            volumes = kept
        else:
            volumes = [Volume(id=1)]
            for ch in chapters:
                ch.volume = 1
        self._extend_chapters(chapters, novel.title)
        novel.volumes = volumes
        novel.chapters = chapters
        if not chapters:
            raise LNException(f"No chapters found in table of contents: {novel.url}")

    def _extend_chapters(self, chapters: list[Chapter], novel_title: str = "") -> None:
        """Follow NEXT links past a stale TOC (Honey's TOC stops at chapter 71
        while posts continue to 90): append chapters while the next page's
        number is exactly the expected successor. Best-effort: any failure
        keeps the chapters already collected from the TOC."""
        if not chapters:
            return
        last_number = _number_of(chapters[-1].title)
        if last_number is None or last_number != int(last_number):
            return
        expected = int(last_number) + 1
        url = chapters[-1].url
        volume = chapters[-1].volume
        base = ""
        used = {_chapter_key(ch.url) for ch in chapters}
        fetched = False
        with best_effort("Chapter extension past the TOC failed", level=logging.WARNING):
            for _ in range(25):
                _, next_url, cur_title, _ = self._chapter_page(url)
                base = _title_base_number(cur_title)[0] or base
                successor: str | None = None
                if next_url and self._same_host(next_url):
                    _, _, next_title, _ = self._chapter_page(next_url)
                    if _title_base_number(next_title)[1] == expected:
                        successor = next_url
                if successor is None:
                    successor = self._rest_successor(base, expected, novel_title)
                if successor is None:
                    return
                if _chapter_key(successor) in used:
                    logger.warning(
                        "Chapter extension successor %s is already listed; stopping at Chapter %s",
                        successor,
                        expected - 1,
                    )
                    return
                used.add(_chapter_key(successor))
                chapters.append(
                    Chapter(
                        id=len(chapters) + 1,
                        url=successor,
                        title=f"Chapter {expected}",
                        volume=volume,
                    )
                )
                url = successor
                expected += 1
            # Reached only when the loop appended the full 25 without
            # returning (every early exit above returns).
            logger.warning(
                "Chapter extension stopped at the 25-chapter cap after "
                "Chapter %s (%s); more chapters may follow",
                expected - 1,
                url,
            )
            fetched = True
        if not fetched:
            return

    # -- WP REST helpers (duplicate URLs, NEXT-chain gaps) ------------------- #

    def _same_host(self, url: str) -> bool:
        return bool(url) and urlparse(url).netloc in (
            "",
            urlparse(self.base_url[0]).netloc,
        )

    def _rest_records(self, endpoint: str, query: str) -> list[dict[str, Any]]:
        data = self.scraper.get_json(f"{self.base_url[0]}wp-json/wp/v2/{endpoint}?{query}")
        if not isinstance(data, list):
            return []
        return [rec for rec in data if isinstance(rec, dict)]

    @staticmethod
    def _record_title(rec: dict[str, Any]) -> str:
        title = rec.get("title")
        if isinstance(title, dict):
            return squash_html_text(title.get("rendered", ""))
        return ""

    def _rest_by_slug(
        self, slug: str, endpoints: tuple[str, ...]
    ) -> tuple[str, float | None, str, str] | None:
        """(base, number, link, endpoint) for the record with this exact slug."""
        for endpoint in endpoints:
            records = self._rest_records(
                endpoint,
                f"slug={quote(slug, safe='')}&per_page=100&_fields=link,title,slug",
            )
            for rec in records:
                link = str(rec.get("link") or "")
                if str(rec.get("slug") or "") != slug and _slug_of(link) != slug:
                    continue
                base, number = _title_base_number(self._record_title(rec))
                return base, number, link, endpoint
        return None

    def _rest_search_chapter(self, base: str, expected: int) -> str | None:
        """The post or page titled "<base> … Chapter <expected>", via WP search
        over posts and pages (older chapters are pages, newer ones posts).

        A "[part 2]" record matches the same base+number as part 1, so an
        unmarked or part-1 record wins (search order within that tier) and
        the first part >= 2 is only a fallback when neither endpoint has a
        tier-1 record: starting at part 2 would lose part 1, since the part
        merge in download_chapter only walks forward."""
        base = squash_html_text(base).rstrip(" :–—-").strip()
        if not base:
            return None
        fallback: str | None = None
        for endpoint in ("posts", "pages"):
            records = self._rest_records(
                endpoint,
                f"per_page=100&_fields=link,title,slug&search={quote_plus(f'Chapter {expected}')}",
            )
            for rec in records:
                title = self._record_title(rec)
                cand_base, cand_number = _title_base_number(title)
                if cand_number != expected or cand_base.lower() != base.lower():
                    continue
                link = str(rec.get("link") or "")
                if not link or not self._same_host(link):
                    continue
                part = _part_of(title)
                if part is None or part[1] == 1:
                    return link
                if fallback is None:
                    fallback = link
        return fallback

    def _rest_sibling_chapter(
        self, dup_url: str, base: str, expected: int, dup_endpoint: str
    ) -> str | None:
        """Sibling-slug lookup (``ygtwhv-89`` -> ``ygtwhv-88``): the records
        whose titles carry no "Chapter" word are invisible to WP search."""
        slug = _slug_of(dup_url)
        m = re.search(r"(\d+)$", slug)
        if not m:
            return None
        prefix = slug[: m.start(1)]
        candidates = [prefix + str(expected)]
        if prefix.endswith("chapter-"):
            candidates.append(prefix.removesuffix("chapter-") + str(expected))
        else:
            candidates.append(prefix + "chapter-" + str(expected))
        other = "posts" if dup_endpoint == "pages" else "pages"
        seen: set[str] = set()
        for candidate in candidates:
            if candidate in seen or candidate == slug:
                continue
            seen.add(candidate)
            found = self._rest_by_slug(candidate, (dup_endpoint, other))
            if not found:
                continue
            f_base, f_number, f_link, _ = found
            if (
                f_number == expected
                and f_base.lower() == squash_html_text(base).rstrip(" :–—-").strip().lower()
                and f_link
                and self._same_host(f_link)
            ):
                return f_link
        return None

    def _resolve_expected_chapter_url(
        self,
        base: str,
        expected: int,
        dup_url: str,
        dup_endpoint: str,
        novel_title: str = "",
    ) -> str | None:
        url = self._rest_search_chapter(base, expected)
        if url:
            return url
        url = self._rest_sibling_chapter(dup_url, base, expected, dup_endpoint)
        if url:
            return url
        novel_base = squash_html_text(novel_title or "")
        if novel_base and novel_base.lower() != squash_html_text(base).lower():
            return self._rest_search_chapter(novel_base, expected)
        return None

    def _rest_successor(self, base: str, expected: int, novel_title: str = "") -> str | None:
        """A chapter the NEXT chain missed (some Honey posts print no next
        link), found by its site title through the posts/pages search."""
        url = self._rest_search_chapter(base, expected)
        if url:
            return url
        novel_base = squash_html_text(novel_title or "")
        if novel_base and novel_base.lower() != squash_html_text(base).lower():
            return self._rest_search_chapter(novel_base, expected)
        return None

    @staticmethod
    def _endpoint_order(url: str) -> tuple[str, ...]:
        # Dated permalinks are posts; flat slugs are pages first.
        if re.match(r"^/\d{4}/\d{2}/\d{2}/", urlparse(url).path):
            return ("posts",)
        return ("pages", "posts")

    def _resolve_duplicate_urls(
        self, chapters: list[Chapter], novel_title: str = ""
    ) -> list[Chapter]:
        """TOC entries that share one URL (the site's "wrong link on purpose"
        rows): give the URL to the chapter it really belongs to and resolve
        the others through WP REST; drop what cannot be resolved."""
        groups: dict[str, list[Chapter]] = {}
        for chapter in chapters:
            groups.setdefault(_chapter_key(chapter.url), []).append(chapter)
        dup_groups = {k: v for k, v in groups.items() if len(v) > 1}
        if not dup_groups:
            return chapters
        used = {k for k, v in groups.items() if len(v) == 1}
        dropped: set[int] = set()
        for dup_key, group in dup_groups.items():
            dup_url = group[0].url
            logger.warning(
                "Duplicate chapter URL %s shared by %s; resolving via WP REST",
                dup_url,
                [c.title for c in group],
            )
            fetched = False
            with best_effort(f"Duplicate resolution for {dup_url} failed", level=logging.WARNING):
                self._resolve_dup_group(group, used, dropped, novel_title)
                fetched = True
            if not fetched:
                for chapter in group[1:]:
                    dropped.add(id(chapter))
                used.add(dup_key)
        kept = [c for c in chapters if id(c) not in dropped]
        for i, chapter in enumerate(kept, start=1):
            chapter.update(id=i)
        return kept

    def _resolve_dup_group(
        self,
        group: list[Chapter],
        used: set[str],
        dropped: set[int],
        novel_title: str = "",
    ) -> None:
        dup_url = group[0].url
        dup_key = _chapter_key(dup_url)
        endpoints = self._endpoint_order(dup_url)
        info = None
        with best_effort(f"REST slug lookup for {dup_url} failed", level=logging.WARNING):
            info = self._rest_by_slug(_slug_of(dup_url), endpoints)
        numbers = [_number_of(c.title) for c in group]
        if info is not None:
            base, true_number, dup_link, dup_endpoint = info
        else:
            base = squash_html_text(novel_title or "")
            true_number, dup_link, dup_endpoint = None, dup_url, endpoints[0]
        owner: int | None = None
        if true_number is not None:
            matches = [i for i, n in enumerate(numbers) if n == true_number]
            if matches:
                owner = matches[0]
            # No match: the URL belongs to a chapter outside this group;
            # resolve every entry by its own number and emit the URL for none.
        else:
            owner = 0
        if owner is not None:
            group[owner].url = dup_link or dup_url
            used.add(dup_key)
            indexes = [i for i in range(len(group)) if i != owner]
        else:
            indexes = list(range(len(group)))
        for i in indexes:
            chapter = group[i]
            number = numbers[i]
            resolved: str | None = None
            if number is not None and number == int(number):
                with best_effort(
                    f"REST resolution for {chapter.title} ({dup_url}) failed",
                    level=logging.WARNING,
                ):
                    resolved = self._resolve_expected_chapter_url(
                        base, int(number), dup_url, dup_endpoint, novel_title
                    )
            if resolved and _chapter_key(resolved) not in used:
                chapter.url = resolved
                used.add(_chapter_key(resolved))
            else:
                logger.warning(
                    "Dropping chapter %r: duplicate URL %s could not be resolved to its own post",
                    chapter.title,
                    dup_url,
                )
                dropped.add(id(chapter))

    def _cover_from(self, container: Tag, soup: BeautifulSoup) -> str | None:
        for img in container.find_all("img"):
            src = str(img.get("data-src") or img.get("src") or "")
            if not src or "gravatar" in src or "avatar" in src:
                continue
            if re.search(r"placeholder|default|no-?image", src, re.IGNORECASE):
                continue
            width_match = re.search(r"[?&]w=(\d+)", src)
            width = int(width_match.group(1)) if width_match else 0
            try:
                width = max(width, int(str(img.get("width") or "0")))
            except ValueError:
                pass
            if width < 100:
                continue
            if "files.wordpress.com" in src:
                src = src.split("?", 1)[0]
            return self.absolute_url(src)
        meta = soup.find("meta", attrs={"property": "og:image"})
        og = str(meta.get("content") or "") if meta else ""
        if og and "gravatar" not in og and not re.search(r"placeholder|default", og, re.IGNORECASE):
            if "files.wordpress.com" in og:
                og = og.split("?", 1)[0]
            return self.absolute_url(og)
        return None

    # -- chapter body -------------------------------------------------------- #

    def _chapter_page(self, url: str) -> tuple[str, str | None, str, str | None]:
        """Memoized by URL: the NEXT-chain walk previews each successor page
        and then fetches it again as the current page."""
        cache: dict[str, tuple[str, str | None, str, str | None]] | None = getattr(
            self, "_chapter_page_cache", None
        )
        if cache is None:
            cache = {}
            self._chapter_page_cache = cache
        if url in cache:
            return cache[url]
        result = self._chapter_page_uncached(url)
        cache[url] = result
        return result

    def _chapter_page_uncached(self, url: str) -> tuple[str, str | None, str, str | None]:
        soup = self._get_soup(url)
        title = squash_html_text(soup.title.get_text(" ", strip=True) if soup.title else "")
        container = (
            soup.select_one(".entry-content") or soup.select_one("article") or soup.body or soup
        )
        next_url: str | None = None
        link_url: str | None = None
        for a in container.find_all("a", href=True):
            href = str(a.get("href") or "")
            text = squash_html_text(a.get_text(" ", strip=True))
            if next_url is None and text.lower() == "next":
                next_url = href
            if (
                link_url is None
                and href.rstrip("/") != url.rstrip("/")
                and urlparse(href).netloc in ("", urlparse(self.base_url[0]).netloc)
                and _CHAPTER_NUMBER.search(text)
                and "chapter" in href.lower()
                and not any(self._is_author_box(p) for p in a.parents)
            ):
                link_url = href
            if next_url is not None and link_url is not None:
                break
        if next_url is None and soup.body is not None:
            # Some posts print the prev/next navigation outside the content.
            for a in soup.body.find_all("a", href=True):
                if any(self._is_author_box(p) for p in a.parents):
                    continue
                if squash_html_text(a.get_text(" ", strip=True)).lower() == "next":
                    next_url = str(a.get("href") or "")
                    break
        for el in list(container.find_all(True)):
            if el.parent is None:
                continue
            marker = " ".join(str(c) for c in el.get("class") or []) + str(el.get("id") or "")
            if self._is_author_box(el) or "wpdiscuz" in marker.lower():
                el.decompose()
        blocks = list(container.find_all(["p", "div"], recursive=False))
        kept = 0
        for block in blocks[:8]:
            if kept >= 2:
                break
            text = squash_html_text(block.get_text(" ", strip=True))
            if _is_boiler_lead(text):
                block.decompose()
            else:
                kept += 1
        for block in blocks:
            if block.parent is None:
                continue
            text = squash_html_text(block.get_text(" ", strip=True))
            if text and len(text) < 80 and _LEAD_NAV.match(text):
                block.decompose()
        return self.cleaner.extract_contents(container), next_url, title, link_url

    def download_chapter(self, chapter: Chapter) -> None:
        body, next_url, title, link_url = self._chapter_page(chapter.url)
        text_len = len(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body)).strip())
        if text_len < 1200 and link_url:
            # Announcement stub (a project-launch post): the chapter text is
            # on the page it links to; keep the stub's note in front of it,
            # but only when that page really is this chapter.
            chapter_number = _number_of(chapter.title)
            if chapter_number is not None:
                linked, _, linked_title, _ = self._chapter_page(link_url)
                linked_number = _title_base_number(linked_title)[1]
                linked_len = len(re.sub(r"<[^>]+>", " ", linked).strip())
                if linked_number == chapter_number and linked_len > text_len:
                    chapter.body = body + linked
                    return
        parts = [body]
        current = _part_of(_SITE_SUFFIX.sub("", title))
        seen = {chapter.url}
        while current is not None and next_url and next_url not in seen and len(parts) < 5:
            seen.add(next_url)
            nxt_body, nxt_next, nxt_title, _ = self._chapter_page(next_url)
            nxt = _part_of(_SITE_SUFFIX.sub("", nxt_title))
            if nxt is None or nxt[0].lower() != current[0].lower() or nxt[1] != current[1] + 1:
                break
            parts.append(nxt_body)
            current = nxt
            next_url = nxt_next
        chapter.body = "".join(parts)
