"""Oyen's Blog (oyensblog.com): English translations of BL and romance web novels.

Blogger; one novel = one label, but the label list also holds genre and event
labels (BG, BL, MMORPG, AFA...). The catalog is the label list minus umbrella
labels, keeping only labels whose posts link a novel page, one label per page.
Chapters are the label feed posts ("Title: Chapter N - Name"), oldest first;
body is ``div.post-body.entry-content``. Each chapter ends with
"Previous / Table of Content / Next" links and a "Translator: Oyen" line; both are
removed from the body, the translator goes to ``translators``.

Metadata comes from the novel's static "Table of Content" page (``/p/<slug>.html``,
linked from the first chapter): title, status, synopsis, raw source. The site
shows no cover or author on it, so those stay empty.

Live check: no locked posts found (triage: 0 in the newest 51; QC chapters are
full text). ``is_adult`` is set when a novel's posts carry an adult-content label.
"""

from __future__ import annotations

from collections import Counter
import logging
import re
from typing import Any
from urllib.parse import quote

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_FEED_PAGE = 50  # Blogger returns about 50 entries per page whatever max-results says
_MAX_PAGES = 40
_NAV_TEXTS = {
    "previous chapter",
    "next chapter",
    "table of content",
    "table of contents",
}
_STATUS = {
    "completed": NovelStatus.completed.value,
    "ongoing": NovelStatus.ongoing.value,
    "hiatus": NovelStatus.hiatus.value,
}
# "Novel name: Chapter 86 - Title" -> "Chapter 86 - Title"
# Separator-only lines ("----------", "——", "**") in bodies and blurbs.
_SEPARATOR_RE = re.compile(r"[\s\-–—_*~=]{2,}|\*\*")
# Content-warning labels on posts ("Rape" is one on the live site).
_ADULT_LABEL_RE = re.compile(
    r"^(?:rape|r-?18\+?|smut|mature|nsfw|adult|explicit|18\+)$", re.IGNORECASE
)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


_PREFIX_RE = re.compile(
    r"^[^:]{1,160}:\s+(?=(?:Chapter|Extra|Bonus|Prologue|Epilogue|Side Story|Special)\b)",
    re.IGNORECASE,
)


class OyensBlogCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = [
        "https://www.oyensblog.com/",
        "https://oyensblog.com/",
    ]
    language = "en"

    #: site-level umbrella labels (genres, BL/BG), never novels
    excluded_label_re = re.compile(
        r"^(?:BL|BG|Boys Love|Boy Girl|Yaoi|Shounen Ai|Drama|Romance|Entertainment|Fantasy"
        r"|Comedy|Harem|Sci-fi|Modern|Action|Historical|Tragedy|Psychological|Thriller|Horror"
        r"|Wuxia|Martial Arts|Gender Bender|Soul Swap|Slice of Life"
        r"|Online Game|Online Games|Online Dating|Streaming|Light Novel|Translated Novel"
        r"|Novel Terjemahan|Game|Anime|Review|Diary|Event|Food Review|Game Review)$",
        re.IGNORECASE,
    )
    require_novel_page = True
    body_selector = "div.post-body.entry-content"

    def initialize(self) -> None:
        # Translator's support footer, repeated at the end of chapters.
        self.cleaner.bad_text_regex.add(
            r"^(?:<[^>]+>|\W|\xa0)*(?:If you like my translation, please support me by buying me a coffee:?"
            r"|https?://ko-fi\.com/oyen0710 or https?://trakteer\.id/oyens\S*)(?:<[^>]+>|\W|\xa0)*$"
        )

    # -- catalog ------------------------------------------------------- #

    def list_labels(self) -> list[str]:
        """One label per novel page: several labels (genre aliases, short codes)
        can point at the same novel. The label named like the page wins."""
        by_slug: dict[str, str] = {}
        order: list[str] = []
        for label in super().list_labels():
            slug = self.novel_page_slug(label)
            if slug is None:
                continue
            if slug not in by_slug:
                by_slug[slug] = label
                order.append(slug)
            elif _norm(label) == _norm(self.pages().get(slug, "")):
                by_slug[slug] = label
        return [by_slug[s] for s in order]

    def novel_page_slug(self, label: str, entries: Any = None) -> str | None:
        """The label's posts must link a novel page (template rule). Among the
        pages, one whose title equals the label wins over the most-linked page,
        which can be a related novel (cross-links between chapters)."""
        linked = super().novel_page_slug(label, entries)
        if linked is None:
            return None
        want = _norm(label)
        for slug, title in self.pages().items():
            if want and _norm(title) == want:
                return slug
        return linked

    # -- novel --------------------------------------------------------- #

    def _label_entries(self, label: str) -> list[dict[str, Any]]:
        """Feed walk: Blogger caps pages at about 50 entries, so step by the
        number actually returned and stop on a page with nothing new."""
        entries: list[dict[str, Any]] = []
        seen = set()
        total = None
        start = 1
        for _ in range(_MAX_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/summary/-/{quote(label)}"
                f"?alt=json&max-results={_FEED_PAGE}&start-index={start}"
            )
            feed = data.get("feed", {})
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for e in batch:
                link = next(
                    (x["href"] for x in e.get("link", []) if x.get("rel") == "alternate"),
                    None,
                )
                if link and link not in seen:
                    seen.add(link)
                    entries.append(e)
                    new += 1
            if not batch or new == 0 or len(seen) >= total:
                break
            start += len(batch)
        return entries

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        label = self.novel_label()
        novel.title = self.label_title(label)
        entries = self._label_entries(label)
        entries.sort(key=lambda e: e.get("published", {}).get("$t", ""))

        # Tags: post labels that recur across the novel's posts. The novel's own
        # label, the umbrella labels and the other novel labels are not tags.
        skip = {label.lower(), "bl", "bg"} | {x.lower() for x in self.list_labels()}
        counts: Counter[Any] = Counter()
        for e in entries:
            cats = {c.get("term", "").strip() for c in e.get("category", [])}
            if any(_ADULT_LABEL_RE.match(t) for t in cats):
                novel.is_adult = True
            counts.update(t for t in cats if t and t.lower() not in skip)
        min_hits = max(2, len(entries) // 4)
        novel.tags = [t for t, n in counts.most_common() if n >= min_hits][:12]

        seen = set()
        for e in entries:
            title = e.get("title", {}).get("$t", "").strip()
            link = next(
                (x["href"] for x in e.get("link", []) if x.get("rel") == "alternate"),
                None,
            )
            if not link or link in seen or self.skip_title_re.search(title):
                continue
            seen.add(link)
            title = re.sub(r"\s+", " ", _PREFIX_RE.sub("", title)).strip()
            novel.chapters.append(
                Chapter(id=len(novel.chapters) + 1, title=title, url=link, volume=1)
            )
        if not novel.chapters:
            raise LNException(f"No posts under label {label}")
        novel.volumes = [Volume(id=1)]

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Translator credit and the Table of Content link from the newest chapter
        (the oldest ones have no credit), then the first chapter as fallback.
        Title, status, synopsis and raw source come from the Table of Content page."""
        translator = None
        toc_link = None
        for url in dict.fromkeys([novel.chapters[-1].url, novel.chapters[0].url]):
            soup = self.raw_soup(url)
            if translator is None:
                m = re.search(r"Translator\s*:\s*([^\n<]{1,60})", soup.get_text("\n", strip=True))
                if m:
                    translator = m.group(1).strip()
            if toc_link is None:
                body = soup.select_one(self.body_selector)
                if body is not None:
                    toc_link = next(
                        (
                            a.get("href")
                            for a in body.find_all("a")
                            if a.get_text(" ", strip=True).lower() == "table of content"
                        ),
                        None,
                    )
            if translator and toc_link:
                break
        if translator:
            novel.translators = [translator]
        if not toc_link:
            return
        toc = self.raw_soup(toc_link).select_one(self.body_selector)
        if toc is None:
            return
        lines = [
            x.strip()
            for x in toc.get_text("\n", strip=True).split("\n")
            if x.strip() and not _SEPARATOR_RE.fullmatch(x.strip())
        ]
        self._parse_toc(novel, lines)

    def _parse_toc(self, novel: Novel, lines: list[str]) -> None:
        for line in lines:
            m = re.match(r"^TITLE\s*:\s*(.+)$", line)
            if m:
                title = re.sub(r"\s*\([A-Za-z ]{1,12}\)\s*$", "", m.group(1)).strip()
                if title:
                    novel.title = title
            m = re.match(
                r"^CHAPTER\s*:.*\((Completed|Ongoing|Hiatus|On Hiatus)\)",
                line,
                re.IGNORECASE,
            )
            if m:
                key = m.group(1).lower().replace("on ", "")
                novel.status = _STATUS.get(key, NovelStatus.unknown.value)
            if re.fullmatch(r"jjwxc", line, re.IGNORECASE):
                novel.original_publisher = "jjwxc"

        # Synopsis: the lines after the header block (TITLE/CHAPTER/SCHEDULE,
        # Raw source, links, dashes) up to the chapter list.
        header = re.compile(
            r"^(TITLE|CHAPTER|SCHEDULE|Raw)\s*:|^[-–—]{5,}$|^\($|^\)$|^here$|^jjwxc$|^Novel\s?update|^Raw link$",
            re.IGNORECASE,
        )
        stop = re.compile(
            r"^(Table of Content|Chapter\s+\d|Extra\s+\d|-?Bonus|Prologue)",
            re.IGNORECASE,
        )
        out: list[str] = []
        started = False
        for line in lines:
            if not started:
                if header.search(line):
                    continue
                started = True
            if stop.search(line) or header.search(line):
                break
            out.append(line)
        if out:
            novel.synopsis = "\n".join(out)

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")

        for a in body.find_all("a"):
            if a.get_text(" ", strip=True).lower() in _NAV_TEXTS:
                nav = a.find_parent("div") or a.parent
                if nav is None:
                    continue
                if len(nav.get_text(" ", strip=True)) < 200:
                    nav.decompose()
        for el in body.find_all(["p", "div", "span"]):
            if _SEPARATOR_RE.fullmatch(el.get_text("", strip=True)) and not el.find(
                ["img", "iframe"]
            ):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return
