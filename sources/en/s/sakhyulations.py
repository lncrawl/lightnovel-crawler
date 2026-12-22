"""www.sakhyulations.com (Sakhyulations) — human English translations of
Chinese web novels, WordPress page hierarchy.

Novels are the child pages of the ``/novel/`` index page (WP REST ``pages``
with that parent); chapter pages sit under their novel page. A novel page
holds labelled ``<h6>`` fields (Author, Translator, Editors, Raw Name), a
cover as a CSS background image, a summary column and a table-of-contents
list (``p.toc``) whose non-link headings start a new volume when there are
several. Chapter ``p.toc`` links to a child page whose text names a
chapter/part are the chapters; other child pages (e.g. a character guide)
and externally hosted chapters listed without a link are not. Chapter
bodies are ``div.entry-content``: the top navigation row, the
Index/Next footer line, Ezoic ad placeholders and share buttons are removed.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any, Iterable
import unicodedata
from urllib.parse import quote_plus, urlparse

from bs4.element import NavigableString

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_FIELDS = "_fields=id,link,title,slug,parent,menu_order"
_CHAPTER_WORD_RE = re.compile(r"\b(?:chapter|part|prologue|epilogue)\b", re.IGNORECASE)
_CHILD_SLUG_RE = re.compile(r"^(?:chapter-|part-|prologue|epilogue)", re.IGNORECASE)
_NAV_LINE_RE = re.compile(
    r"\bIndex\b.*\b(?:Previous|Next)\b|\b(?:Previous|Next)\b.*\bIndex\b",
    re.IGNORECASE,
)
_SUPPORT_RE = re.compile(r"^Please support the Official\b", re.IGNORECASE)
# Near the line start (a short lead-in such as "Like always, " may
# precede the appeal, and the ko-fi <a> may already have split the line
# into bare text fragments), so a story sentence mentioning support or
# ko-fi mid-paragraph is not mistaken for the appeal line. The prefix
# cannot cross a sentence terminator. The chapter path also accepts a
# ko-fi <a> inside the same node as an appeal.
_KOFI_LINE_RE = re.compile(
    r"^[^.!?]{0,40}?\b(?:if you wish to support|support (?:us|me) on|turn off adblock)",
    re.IGNORECASE,
)
_KOFI_LINK_RE = re.compile(r"ko-fi", re.IGNORECASE)
_SUMMARY_HEAD_RE = re.compile(r"^(?:translator[\u2019']s\s+)?summary\s*:?$", re.IGNORECASE)
_CJK_PAREN_RE = re.compile(r"\s*\([^()]*[\u4e00-\u9fff][^()]*\)\s*$")
_BG_URL_RE = re.compile(r"url\(['\"]?([^)'\"]+)")


def _title_of(rec: dict[str, Any]) -> str:
    rendered = str((rec.get("title") or {}).get("rendered") or "")
    return unicodedata.normalize("NFC", html.unescape(re.sub(r"<[^>]+>", "", rendered))).strip()


def _split_people(value: str) -> list[str]:
    people: list[str] = []
    for part in re.split(r"\s*&\s*|,\s*", value):
        cleaned = _clean_author(part)
        if cleaned and cleaned.lower() not in ("and",):
            people.append(cleaned)
    return people


def _clean_author(value: str) -> str:
    return _CJK_PAREN_RE.sub("", value).strip()


class SakhyulationsCrawler(CrawlerTemplate):
    can_search = True
    base_url = ["https://www.sakhyulations.com/"]
    language = "en"

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            [
                ".sharedaddy",
                ".wpulike",
                "[id^='ezoic-pub-ad-placeholder']",
            ]
        )

    # -- catalog (WP REST pages) --------------------------------------- #

    def _index_id(self) -> int | None:
        data = self.scraper.get_json(f"{self.base_url[0]}wp-json/wp/v2/pages?slug=novel&_fields=id")
        if isinstance(data, list) and data:
            return int(data[0]["id"])
        return None

    def _pages(self, query: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for page in range(1, 21):
            try:
                resp = self.scraper.get(
                    f"{self.base_url[0]}wp-json/wp/v2/pages?{query}&page={page}"
                )
            except Exception as e:
                # WP answers 400 (rest_post_invalid_page_number) past the
                # last page when the count is an exact multiple of per_page.
                code = getattr(getattr(e, "response", None), "status_code", None)
                if code == 400 and page > 1:
                    break
                raise
            data = resp.json()
            batch = data if isinstance(data, list) else []
            total_pages_raw = str(resp.headers.get("X-WP-TotalPages") or "")
            total_pages = int(total_pages_raw) if total_pages_raw.isdigit() else None
            new = 0
            for rec in batch:
                link = str(rec.get("link") or "")
                if link and link not in seen:
                    seen.add(link)
                    out.append(rec)
                    new += 1
            if not batch or new == 0 or len(batch) < 100:
                break
            if total_pages is not None and page >= total_pages:
                break
        return out

    def _novel_records(self) -> list[dict[str, Any]]:
        index_id = self._index_id()
        if index_id is None:
            return []
        return self._pages(f"parent={index_id}&per_page=100&{_FIELDS}")

    def search(self, query: str) -> Iterable[SearchResult]:
        index_id = self._index_id()
        if index_id is None:
            return []
        recs = self._pages(f"search={quote_plus(query)}&per_page=100&{_FIELDS}")
        results = [
            SearchResult(title=_title_of(r), url=str(r["link"]))
            for r in recs
            if r.get("parent") == index_id and r.get("link")
        ]
        return results[:50]

    def _novel_slug(self) -> str:
        parts = [p for p in urlparse(self._novel_url).path.split("/") if p]
        # /novel/<slug>/ -> slug is the segment after "novel"
        if "novel" in parts:
            i = parts.index("novel")
            if i + 1 < len(parts):
                return parts[i + 1]
        return parts[-1] if parts else ""

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        soup = self.scraper.get_soup(self._novel_url)
        content = soup.select_one("div.entry-content")
        if not content:
            raise LNException(f"No novel content at {self._novel_url}")
        heading = soup.select_one("h1.entry-title") or soup.select_one("h1")
        if not heading:
            raise LNException(f"No title at {self._novel_url}")
        self._novel.title = unicodedata.normalize("NFC", heading.get_text(" ", strip=True))

        for h6 in content.find_all("h6"):
            label = h6.get_text(" ", strip=True).lower()
            # The value is the <p> immediately after the heading; a missing
            # value must not steal a later paragraph (summary/next field).
            next_el = h6.next_sibling
            value_el = next_el if next_el and next_el.name == "p" else None
            value = value_el.get_text(" ", strip=True) if value_el else ""
            if not value:
                continue
            if label == "author":
                self._novel.author = _clean_author(value)
            elif label in ("raw name", "original title", "raw title"):
                if value != self._novel.title and value not in self._novel.alternative_titles:
                    self._novel.alternative_titles.append(value)
            elif label == "translator":
                self._novel.translators = _split_people(value)
            elif label in ("editor", "editors"):
                self._novel.editors = _split_people(value)

        for div in content.find_all("div"):
            style = str(div.get("style") or "")
            m = _BG_URL_RE.search(style)
            if m and "background" in style:
                url = self.absolute_url(m.group(1).strip())
                # Discord attachment URLs expire; no cover beats a dead one.
                self._novel.cover_url = (
                    "" if urlparse(url).hostname == "cdn.discordapp.com" else url
                )
                break

        summary = content.select_one(".col-sm-8")
        if summary:
            lines = [
                unicodedata.normalize("NFC", p.get_text(" ", strip=True))
                for p in summary.find_all("p")
            ]
            lines = [x for x in lines if x and not _SUMMARY_HEAD_RE.match(x)]
            if lines:
                self._novel.synopsis = "\n".join(lines)

        slug = self._novel_slug()
        seen: set[str] = set()
        # Arc headings become volumes only when the site uses several; a lone
        # heading (an intro chapter before "The First Arc"...) stays flat.
        headings = 0
        for p in content.find_all("p", class_="toc"):
            if not p.find("a", href=True):
                text = p.get_text(" ", strip=True)
                if text and not _CHAPTER_WORD_RE.match(text):
                    headings += 1
        use_headings = headings >= 2
        pending: str | None = None
        current_volume = 0
        for p in content.find_all("p", class_="toc"):
            a = p.find("a", href=True)
            if not a:
                text = p.get_text(" ", strip=True)
                if use_headings and text and not _CHAPTER_WORD_RE.match(text):
                    pending = unicodedata.normalize("NFC", text)
                continue
            href = str(a["href"])
            parts = [x for x in urlparse(href).path.split("/") if x]
            if slug not in parts or parts.index(slug) + 1 >= len(parts):
                continue
            child = parts[parts.index(slug) + 1]
            text = a.get_text(" ", strip=True)
            if not (_CHAPTER_WORD_RE.search(text) or _CHILD_SLUG_RE.match(child)):
                continue
            url = self.absolute_url(href)
            key = urlparse(url).path.rstrip("/")
            if key in seen:
                continue
            seen.add(key)
            if pending is not None:
                self._novel.volumes.append(Volume(id=len(self._novel.volumes) + 1, title=pending))
                pending = None
            elif not self._novel.volumes:
                self._novel.volumes.append(Volume(id=1, title=""))
            current_volume = self._novel.volumes[-1].id
            self._novel.chapters.append(
                Chapter(
                    id=len(self._novel.chapters) + 1,
                    title=unicodedata.normalize("NFC", text),
                    url=url,
                    volume=current_volume,
                )
            )
        if not self._novel.chapters:
            raise LNException(f"No chapters listed at {self._novel_url}")
        if len(self._novel.volumes) == 1:
            self._novel.volumes[0].title = ""

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("div.entry-content")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        body_tag = body.tag
        if not body_tag:
            raise LNException(f"No chapter body at {chapter.url}")
        share_likes: list[Any] = list(body.select(".sharedaddy, .wpulike"))
        nav_rows: list[Any] = [row for row in body.select("div.row") if row.select_one("a.btn-arc")]
        furniture_ps: list[Any] = []
        for p in body.find_all(["p", "h3"]):
            text = p.get_text(" ", strip=True)
            has_kofi_link = bool(p.find("a", href=_KOFI_LINK_RE))
            if (
                _SUPPORT_RE.match(text)
                or (len(text) < 400 and (_KOFI_LINE_RE.match(text) or has_kofi_link))
                or (len(text) < 60 and _NAV_LINE_RE.search(text))
            ):
                furniture_ps.append(p)
        # The same support line is sometimes a bare ko-fi button link
        # directly in entry-content, not wrapped in a <p>.
        bare_kofi_links: list[Any] = [
            a
            for a in body.find_all("a", href=True)
            if a.parent.tag is body_tag and _KOFI_LINK_RE.search(str(a.get("href") or ""))
        ]
        furniture = share_likes + nav_rows + furniture_ps + bare_kofi_links
        # Drop only an <hr> directly adjacent to a block actually stripped
        # (nav row, support line, share/like widgets). A mid-story <hr> is
        # a scene break and stays; the cleaner dedupes runs of them.
        adjacent_hrs: set[Any] = set()
        for el in furniture:
            for sib in (el.previous_sibling, el.next_sibling):
                if sib and sib.name == "hr":
                    adjacent_hrs.add(sib)
        for hr in adjacent_hrs:
            hr.decompose()
        for el in furniture:
            if el.parent:
                el.decompose()
        for el in body.select("[id^='ezoic-pub-ad-placeholder']"):
            el.decompose()
        for node in list(body_tag.find_all(string=True)):
            if (
                isinstance(node, NavigableString)
                and node.parent is body_tag
                and len(str(node).strip()) < 400
                and _KOFI_LINE_RE.match(str(node).strip())
            ):
                node.extract()
        return self.cleaner.extract_contents(body)
