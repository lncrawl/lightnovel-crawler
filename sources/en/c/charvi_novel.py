"""charvi-novel.blogspot.com (Charvi Novel): English BL/GL web novels, Blogger.

One label per novel: a label is a novel when a post is titled with it (its info
record, empty body, carrying the status, genre and rating labels). Genre, status,
rating and group labels have no such post. Info records are dropped from the
chapter list; their labels give the status, genre tags and NSFW flag, and their
post page gives the author, cover and synopsis.

Early access: a post whose text says "This chapter is set to be released ...
support us on Ko-fi" is locked. Locked posts are dropped from the list (one
full-content feed walk per novel, logged as a count) and the template's
locked_re also refuses them at download.

Author, cover and synopsis come from each novel's info post page: the blurb
paragraphs, then the cover image, then an #extra-info list with an "Author:"
entry. The footer "Charvinovel" is removed from the bodies, and so is a body
heading that repeats the chapter title (the downloader adds its own).
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)
_MAX_PAGES = 20
_STATUS = {"completed": NovelStatus.completed.value, "ongoing": NovelStatus.ongoing.value}
_NOT_TAGS = {"chapter", "project", "series", "cn", "wn", "completed", "ongoing", "nsfw"}


class CharviNovelCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://charvi-novel.blogspot.com/"]
    language = "en"
    locked_re = re.compile(
        r"set to be released|Get instant access to all chapters|This chapter is locked",
        re.IGNORECASE,
    )

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_text_regex.add("Charvinovel")
        self._scans: dict[str, dict[str, Any]] = {}
        self._info_titles: set[str] | None = None

    def list_labels(self) -> list[Any]:
        """Novel labels: the labels that have an info record, a post titled with
        the label. Genre, status, rating and group labels have no such post."""
        if self._info_titles is None:
            titles: set[str] = set()
            start = 1
            for _ in range(_MAX_PAGES):
                data = self.scraper.get_json(
                    f"{self.home_url}feeds/posts/summary?alt=json&max-results=500&start-index={start}"
                )
                batch = (data.get("feed", {}) or {}).get("entry") or []
                for e in batch:
                    titles.add(re.sub(r"[^a-z0-9]+", "", e.get("title", {}).get("$t", "").lower()))
                if not batch:
                    break
                start += len(batch)
            self._info_titles = titles
        return [
            t
            for t in super().list_labels()
            if re.sub(r"[^a-z0-9]+", "", t.lower()) in self._info_titles
        ]

    def _scan(self, label: str) -> dict[str, Any]:
        """One full-content feed walk per label: total posts, locked post URLs
        and the info record (the post titled as the novel). Cached per label."""
        if label in self._scans:
            return self._scans[label]
        scan: dict[str, Any] = {"total": 0, "locked": set(), "info": None}
        start = 1
        for _ in range(_MAX_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default/-/{quote(label)}"
                f"?alt=json&max-results=150&start-index={start}"
            )
            batch = (data.get("feed", {}) or {}).get("entry") or []
            for e in batch:
                scan["total"] += 1
                link = next(x["href"] for x in e["link"] if x.get("rel") == "alternate")
                if re.sub(r"[^a-z0-9]+", "", e.get("title", {}).get("$t", "").lower()) == re.sub(
                    r"[^a-z0-9]+", "", label.lower()
                ):
                    scan["info"] = e
                    continue
                text = self.raw_make_soup(e.get("content", {}).get("$t", "")).get_text(
                    " ", strip=True
                )
                if self.locked_re is not None and self.locked_re.search(text):
                    scan["locked"].add(link)
            if not batch:
                break
            start += len(batch)
        self._scans[label] = scan
        return scan

    def download_chapter(self, chapter: Chapter) -> None:
        """The template's body without a leading heading that repeats the title."""
        super().download_chapter(chapter)
        soup = self.raw_make_soup(chapter.body or "")
        core = re.sub(r"\s*\(.*\)$", "", chapter.title.strip())
        heading = re.compile(rf"^{re.escape(core)}\s*(?:[:\-–—]|$)", re.IGNORECASE)
        first = next((s for s in soup.find_all(string=True) if s.strip()), None)
        if first is not None and heading.match(first.strip()):
            p = first.find_parent("p")
            first.replace_with("")
            if p is not None and not p.get_text(strip=True) and not p.find("img"):
                p.decompose()
        chapter.body = "".join(str(x) for x in (soup.body or soup).contents)

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        label = self.novel_label()
        scan = self._scan(label)
        super().parse_toc(soup, novel)
        skip = set(scan["locked"])
        info_links = set()
        if scan["info"]:
            info_links.add(
                next(x["href"] for x in scan["info"]["link"] if x.get("rel") == "alternate")
            )
        skip |= info_links
        novel.chapters = [c for c in novel.chapters if c.url not in skip]
        for i, c in enumerate(novel.chapters, 1):
            c.id = i
        logger.info(
            "%s: %d feed posts, %d free chapters, %d early-access (locked) skipped, %d info record skipped",
            label,
            scan["total"],
            len(novel.chapters),
            len(scan["locked"]),
            len(info_links),
        )
        if not novel.chapters:
            raise LNException(f"No free posts under label {label}")

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Status, genre tags and NSFW flag from the info record's labels; author,
        cover and synopsis from the info post's page."""
        info = self._scan(label)["info"]
        if not info:
            return
        terms = [c["term"] for c in info.get("category", [])]
        for t in terms:
            if t.lower() in _STATUS:
                novel.status = _STATUS[t.lower()]
        # A/B/T/F rating letters are not used: A also marks a non-NSFW novel.
        if any(t.lower() == "nsfw" for t in terms):
            novel.is_adult = True
        novel.tags = [
            t
            for t in terms
            if t != label
            and t.lower() not in _NOT_TAGS
            and t.lower() not in _STATUS
            and not re.fullmatch(r"[A-Za-z]", t)
            and not re.fullmatch(r"[\d.]+", t)
        ]
        soup = self.raw_soup(next(x["href"] for x in info["link"] if x.get("rel") == "alternate"))
        for dl in soup.select("#extra-info dl"):
            dt, dd = dl.find("dt"), dl.find("dd")
            if dt and dd and dt.get_text(strip=True).lower() == "author:":
                author = dd.get_text(" ", strip=True)
                if author and author.lower() not in ("n/a", "unknown"):
                    novel.author = author
        cover = soup.select_one("#chapters img[src*='googleusercontent']")
        if cover:
            novel.cover_url = str(cover["src"] or "")
        blurb = soup.select("#synopsis p")
        novel.synopsis = "\n".join(t for t in (p.get_text(" ", strip=True) for p in blurb) if t)
