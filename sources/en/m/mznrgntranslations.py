"""mznrgntranslations.blogspot.com (MZNRGN Translations) — English fan translations, Blogger.

- Catalog: labels that match exactly one row of the Novel List page (the blog's
  novels page, see ``_label_map``), plus labels whose posts link a novel page.
  The row gives the title; otherwise the novel page's title does.
- The code-to-row match is by initials (``P[EC]`` -> "Presumptuous [Entertainment
  Circle]"), not a site link: the site does not link a code to its novel.
- Metadata: the Novel List row (author, alternative title, status, cover), or
  without a row the info block of the novel page. The novel page also gives the
  synopsis and tags.
- Chapters: the label feed; body: ``div.post-body``, with the BACK / TABLE OF
  CONTENTS / NEXT line removed.
- The homepage 301-redirects to the Novel List page on the same host; the
  scraper follows it, so ``base_url`` is unchanged.
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast

from bs4 import Tag

from lncrawl.core.models import Novel, NovelStatus
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_NOVEL_LIST = "p/blog-page_1.html"
_MAX_SYNOPSIS_LINES = 60
_STATUS = {"ongoing": NovelStatus.ongoing.value, "completed": NovelStatus.completed.value}
# Status line of the novel page: "ONGOING", "ON GOING [1/213]", "COMPLETED"
_STATUS_LINE_RE = re.compile(r"^(on\s*going|completed)(?:\s*\[[\d/]+\])?$", re.IGNORECASE)
# Words a title can drop when its label code is built from initials.
_STOP_WORDS = {"a", "an", "the", "of", "to", "as", "in", "on", "for", "is", "be", "and"}
# Per-host caches: Novel List rows [(title, href, info, cover)], label -> row title
_LIST_CACHE: dict[str, list[tuple[Any, ...]]] = {}
_MAP_CACHE: dict[str, dict[str, str]] = {}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _page_info(lines: list[str]) -> tuple[dict[str, str], str]:
    """Author / Alternative Title values and the status word from the info block at
    the top of a novel page ("Author:" then its value, then the status line)."""
    top = lines[:12]
    fields = {k[:-1]: v for k, v in zip(top, top[1:]) if k in ("Author:", "Alternative Title:")}
    for x in top:
        m = _STATUS_LINE_RE.match(x)
        if m:
            return fields, re.sub(r"\s+", "", m.group(1)).lower()
    return fields, ""


def _initial_codes(title: str) -> set[Any]:
    """Initials of a title with stop words optionally dropped, with and without
    bracketed words: "Presumptuous [Entertainment Circle]" -> P, PEC."""
    codes = set()
    for text in (re.sub(r"\[[^\]]*\]", " ", title), re.sub(r"[\[\]]", " ", title)):
        partial = {""}
        for word in re.findall(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)*", text):
            initial = word[0].upper()
            nxt = {p + initial for p in partial}
            if word.lower() in _STOP_WORDS:
                nxt |= partial
            partial = nxt
        codes |= partial
    return codes


class MznrgnCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://mznrgntranslations.blogspot.com/"]
    language = "en"
    has_mtl = False
    body_selector = "div.post-body"

    def initialize(self) -> None:
        super().initialize()
        # Chapter nav line; paragraphs reach the cleaner as HTML, so tags are skipped.
        self.cleaner.bad_text_regex.add(
            r"^(?:<[^>]+>|\W|\xa0)*BACK\s*\|\s*TABLE OF CONTENTS(?:\s*\|\s*NEXT)?(?:<[^>]+>|\W|\xa0)*$"
        )
        # Blogger notice on chapters moved to another post.
        self.cleaner.bad_text_regex.add(
            r"^(?:<[^>]+>|\W|\xa0)*The Chapter has been moved due to blogspot issues\b.*$"
        )

    # -- catalog ------------------------------------------------------- #

    def _label_map(self) -> dict[str, str]:
        """label -> novel title, for labels matching exactly one Novel List row."""
        if self.home_url not in _MAP_CACHE:
            rows = self._novel_rows()
            mapping: dict[str, str] = {}
            for label in super().list_labels():
                code = re.sub(r"[^A-Za-z0-9]", "", label).upper()
                hits = [
                    r[0]
                    for r in rows
                    if any(
                        c == code or (len(code) >= 2 and c.startswith(code))
                        for c in _initial_codes(r[0])
                    )
                ]
                if len(hits) == 1:
                    mapping[label] = hits[0]
                else:
                    logger.info("Label %s matches %d Novel List rows", label, len(hits))
            _MAP_CACHE[self.home_url] = mapping
        return _MAP_CACHE[self.home_url]

    def list_labels(self) -> list[str]:
        mapped = list(self._label_map())
        extra = [t for t in super().list_labels() if t not in mapped and self.novel_page_slug(t)]
        return mapped + extra

    def label_title(self, label: str) -> str:
        return self._label_map().get(label) or super().label_title(label)

    # -- novel list (metadata) ----------------------------------------- #

    def _novel_rows(self) -> list[tuple[Any, ...]]:
        if self.home_url not in _LIST_CACHE:
            soup = self.raw_soup(self.home_url + _NOVEL_LIST)
            rows: list[Any] = []
            table = soup.select_one("div.post-body table")
            for tr in table.select("tr")[1:] if table else []:
                tds = tr.find_all("td")
                if len(tds) < 2 or not tds[0].find("a"):
                    continue
                link = cast(Tag, tds[0].find("a"))
                img = tds[0].find("img")
                rows.append(
                    (
                        link.get_text(" ", strip=True),
                        link.get("href", ""),
                        [x.strip() for x in tds[1].get_text("|", strip=True).split("|")],
                        img.get("src", "") if img else "",
                    )
                )
            _LIST_CACHE[self.home_url] = rows
        return _LIST_CACHE[self.home_url]

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        target = _norm(self.label_title(label))
        row = next((r for r in self._novel_rows() if _norm(r[0]) == target), None)
        slug = None if row else self.novel_page_slug(label)
        if not row and not slug:
            logger.warning("No Novel List row or novel page for label %s", label)
            return
        # The novel page lists: info block (Alternative Title, Author, status word),
        # the synopsis paragraphs, then "Tags:" + value and/or the chapter list.
        href = row[1] if row else f"{self.home_url}p/{slug}"
        page = self.raw_soup(href)
        lines = [x.strip() for x in page.get_text("\n", strip=True).split("\n") if x.strip()]
        if row:
            _, _, info, cover = row
            if cover and "googleusercontent.com" in cover:
                novel.cover_url = re.sub(r"/s\d+/", "/s0/", cover, count=1)
            fields = {k.rstrip(":"): v for k, v in zip(info[::2], info[1::2]) if k.endswith(":")}
            status = info[-1].lower() if info else ""
        else:
            body_lines = [
                x.strip()
                for x in (page.select_one("div.post-body") or page)
                .get_text("\n", strip=True)
                .split("\n")
                if x.strip()
            ]
            fields, status = _page_info(body_lines)
        if fields.get("Author") and not fields["Author"].startswith("["):
            novel.author = fields["Author"]
        alt = fields.get("Alternative Title", "")
        if alt and not alt.startswith("["):
            novel.alternative_titles = [alt]
        if status in _STATUS:
            novel.status = _STATUS[status]

        body = page.select_one("div.post-body") or page
        # The synopsis carries the age notice: "recommended for readers aged 18 and above".
        if re.search(r"aged\s+18\b", body.get_text(" ", strip=True), re.IGNORECASE):
            novel.is_adult = True
        blines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]
        start = next((i for i, x in enumerate(blines) if x.startswith("Calculating")), None)
        if start is None:  # no countdown: the synopsis follows the status word
            start = next((i for i, x in enumerate(blines[:12]) if _STATUS_LINE_RE.match(x)), None)
        if start is not None:
            stop = next(
                (
                    i
                    for i in range(start + 1, len(blines))
                    if blines[i] in ("Tags:", "Chapter List")
                    or "Chapter List" in blines[i]
                    or re.match(r"^CHAPTER\s+\d+", blines[i], re.IGNORECASE)
                ),
                None,
            )
            if stop is None:
                logger.warning(
                    "No synopsis end marker for %s; capping at %d lines",
                    label,
                    _MAX_SYNOPSIS_LINES,
                )
                stop = min(len(blines), start + 1 + _MAX_SYNOPSIS_LINES)
            # Drop field labels ("Note:") and dot separators.
            paras = [
                x
                for x in blines[start + 1 : stop]
                if not re.fullmatch(r"[A-Za-z ]{2,30}:|[.\s]+", x)
            ]
            if paras:
                novel.synopsis = "\n".join(paras)
        tag_i = next((i for i, x in enumerate(lines) if x == "Tags:"), None)
        if tag_i is not None and tag_i + 1 < len(lines):
            novel.tags = [t.strip() for t in lines[tag_i + 1].split(",") if t.strip()]
