"""inkytranslator.blogspot.com (Inky Translator): English translations, Blogger.

One novel per label. Labels are opaque codes, so a novel's title, author and
synopsis come from its intro post, "Title (CODE)". A label is listed when at
least one of its posts is a chapter with text: intro posts, announcements and
chapters the translator moved to another site (stubs) do not count. Stubs are
not read; they are skipped as locked. Status comes from the site's
translated-novels page. Translator notes stay; the watermark lines and the
"Title (CODE)" header are removed.
"""

from __future__ import annotations

import re
from typing import Any, cast
from urllib.parse import quote

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate, _alt_link

_SUMMARY: dict[str, list[dict[str, Any]]] = {}  # "home|label" -> summary feed entries
_INTRO: dict[str, dict[str, Any] | None] = {}  # "home|label" -> {"title", "link"} or None
_STATUS: dict[str, dict[str, str]] = {}  # home -> {title key: status}
_STATUS_WORDS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.cancelled.value,
}
_TITLE_LINE = re.compile(r"^(.+?)\s*\(([^()]{1,20})\)\s*$")
# Site lines to drop from bodies: nav, ornaments, Ko-fi begging, and the
# "Title (CODE)" header that starts each chapter. Matched with .search, which is
# case-sensitive here, so letters are written as classes.
_WATERMARKS = [
    r"Previous/Next Buttons",
    r"^[^A-Za-z0-9]{5,}$",
    r"please consider supporting me on [Kk]o-?[Ff]i",
    r"available in my [Kk]o-?[Ff]i page",
    r"〔(?:PREV|NEXT|TOC)〕",
    r"^[^()]{2,80}\([A-Z][A-Z0-9 ]{1,19}\)\s*$",
]

# The "Title (CODE)" line that opens a chapter body, with any wrapping tags.
_HEADER = re.compile(
    r"^\s*(?:<[^>]+>\s*)*[^<>()\n]{2,80}\([A-Z][A-Z0-9 ]{1,19}\)\s*(?:</[^>]+>\s*)*"
)


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _intro_title(text: str, label: str) -> str:
    """The novel title from a "Title (LABEL)" line, or ""."""
    m = _TITLE_LINE.match(text.strip())
    if m and m.group(2).strip().upper() == label.strip().upper():
        return m.group(1).strip()
    return ""


def _intro_fields(lines: list[str]) -> tuple[str, str]:
    """(author, synopsis) from an intro post's text lines. The author is the
    value after "Author:"; the synopsis is the lines after "Synopsis:" or
    "Description:" up to "Another Synopsis:" or the all-caps chapter heading."""
    author = ""
    synopsis: list[str] = []
    in_synopsis = False
    for i, line in enumerate(lines):
        low = line.lower()
        if not author and low.startswith("author:"):
            author = line[len("author:") :].strip() or (lines[i + 1] if i + 1 < len(lines) else "")
        if low in ("synopsis:", "description:"):
            in_synopsis = True
        elif in_synopsis:
            if low.startswith("another synopsis") or re.fullmatch(r"[A-Z ]{4,}", line):
                break
            synopsis.append(line)
    return author.strip(), "\n".join(x for x in synopsis if x)


class InkyTranslatorCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://inkytranslator.blogspot.com/"]
    language = "en"
    # Moved off-site: the chapter text is a stub here, so the chapter is locked.
    locked_re = re.compile(r"no longer available on this website|moved to Wattpad", re.IGNORECASE)
    skip_title_re = re.compile(
        r"^\s*(announcement|notice|index|table of contents)\b|\([A-Z][A-Z0-9 ]{1,19}\)\s*$",
        re.IGNORECASE,
    )

    # The feed copy of a post stops at the "more" break, so the stub text is only
    # on the post page: _is_locked_entry reads that page (one GET per post).
    skip_locked_in_feed = True

    def initialize(self) -> None:
        super().initialize()
        for pattern in _WATERMARKS:
            self.cleaner.bad_text_regex.add(pattern)

    def _is_locked_entry(self, entry: dict[str, Any]) -> bool:
        link = _alt_link(entry)
        return bool(
            link
            and self.locked_re is not None
            and self.locked_re.search(self._body_text(link or ""))
        )

    # -- catalog ------------------------------------------------------- #

    def _summary(self, label: str) -> list[dict[str, Any]]:
        """Summary feed entries of a label, newest first (cached)."""
        key = f"{self.home_url}|{label}"
        if key not in _SUMMARY:
            entries: list[dict[str, Any]] = []
            start = 1
            while True:
                feed = (
                    self.scraper.get_json(
                        f"{self.home_url}feeds/posts/summary/-/{quote(label, safe='')}"
                        f"?alt=json&max-results=150&start-index={start}"
                    ).get("feed")
                    or {}
                )
                batch = feed.get("entry") or []
                entries += batch
                start += len(batch)
                total = int((feed.get("openSearch$totalResults") or {}).get("$t", 0) or 0)
                if not batch or start > total:
                    break
            _SUMMARY[key] = entries
        return _SUMMARY[key]

    def _intro(self, label: str) -> dict[str, Any] | None:
        """The label's intro post: {"title", "link"}, or None (cached)."""
        key = f"{self.home_url}|{label}"
        if key not in _INTRO:
            found = None
            for e in self._summary(label):
                title = _intro_title(e.get("title", {}).get("$t", ""), label)
                if title:
                    found = {"title": title, "link": _alt_link(e)}
                    break
            _INTRO[key] = found
        return _INTRO[key]

    def _body_text(self, url: str) -> str:
        body = self.raw_soup(url).select_one(self.body_selector)
        return body.get_text("\n", strip=True) if body else ""

    def _live_title(self, label: str) -> str | None:
        """The novel title when the label has a chapter with text, else None.
        Posts are read newest first and the walk stops at the first chapter."""
        for e in self._summary(label):
            link = _alt_link(e)
            if not link or self.skip_title_re.search(e.get("title", {}).get("$t", "")):
                continue
            text = self._body_text(link or "")
            if not text or (self.locked_re is not None and self.locked_re.search(text)):
                continue
            intro = self._intro(label)
            if intro:
                return cast("str | None", intro["title"])
            return _intro_title(text.split("\n", 1)[0], label) or label
        return None

    def _rows(self, build: bool = False) -> list[dict[str, Any]]:
        return self._build_catalog()

    def _build_catalog(self) -> list[dict[str, Any]]:
        rows: list[Any] = []
        for label in self.list_labels():
            title = self._live_title(label)
            if title is not None:
                rows.append({"label": label, "title": title})
        if not rows:
            raise LNException("No label with a chapter of text on the site")
        return rows

    def _result(self, row: dict[str, Any]) -> SearchResult:
        return SearchResult(title=row["title"], url=self.label_url(row["label"]))

    def search(self, query: str) -> list[SearchResult]:
        words = query.lower().split()
        return [
            self._result(r)
            for r in self._rows()
            if all(w in f"{r['label']} {r['title']}".lower() for w in words)
        ][:50]

    def label_title(self, label: str) -> str:
        intro = self._intro(label)
        return intro["title"] if intro else super().label_title(label)

    # -- novel --------------------------------------------------------- #

    def _status_map(self) -> dict[str, str]:
        """Title key -> status from the site's translated-novels page (cached).
        Entries read "➺ Title (Status)"; the status may be split over lines."""
        if self.home_url not in _STATUS:
            table: dict[str, str] = {}
            slug = next(
                (
                    s
                    for s, t in self.pages().items()
                    if re.search(r"translated novels", t, re.IGNORECASE)
                ),
                None,
            )
            if slug:
                text = " ".join(
                    self.raw_soup(f"{self.home_url}p/{slug}").get_text("\n", strip=True).split("\n")
                )
                for chunk in text.split("➺")[1:]:
                    m = re.match(r"\s*(.+?)\s*\(\s*([^()]+?)\s*\)", chunk)
                    if not m:
                        continue
                    word = re.sub(r"[^a-z ]", "", m.group(2).lower()).split()
                    status = _STATUS_WORDS.get(word[0]) if word else None
                    if status:
                        table[_key(m.group(1))] = status
            _STATUS[self.home_url] = table
        return _STATUS[self.home_url]

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        status = self._status_map().get(_key(novel.title))
        if status:
            novel.status = status
        intro = self._intro(label)
        if intro and intro["link"]:
            body = self.raw_soup(intro["link"]).select_one(self.body_selector)
            lines = [
                x.strip() for x in (body.get_text("\n", strip=True) if body else "").split("\n")
            ]
            author, synopsis = _intro_fields(lines)
            if author:
                novel.author = author
            if synopsis:
                novel.synopsis = synopsis

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re is not None and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Moved off-site, not read: {chapter.url}")
        text = self.cleaner.extract_contents(body)
        chapter.body = _HEADER.sub("", text, count=1)
        return
