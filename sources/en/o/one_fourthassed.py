"""one-fourthassed.blogspot.com: English web novel translations, Blogger.

One label = one novel. Every label in the feed is a novel, whatever its wording:
a label that reads like a genre or a single word is still a title. Chapter bodies
checked are full text. The Ko-fi box on the homepage is not a chapter lock.

Chapters: the feed is in publish order, which is not reading order (volume 2
was published out of number order), so chapters are sorted by volume and
number. "Vn - Chapter N" titles become "Chapter N" under a "Volume n" heading;
Prologue, Interlude and Epilogue keep their names and take the volume of the
neighbouring chapter.

Adult: a genre line on a novel's index page that contains R-18 sets is_adult.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from bs4 import BeautifulSoup

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.templates.blogger import BloggerLabelTemplate
from lncrawl.utils.source_tools import drop_matching

logger = logging.getLogger(__name__)
_MAX_SYNOPSIS_LINES = 40

_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}
_NUMBERED = re.compile(r"^V(\d+)\s*-\s*Chapter\s+(\d+)$")
# Body lines that repeat the chapter title, and the "Previous • Next" / "ToC • Next" nav line.
_HEADING_RE = re.compile(r"^Chapter \d+ - ")
_NAV_RE = re.compile(r"^(?:Previous|ToC|Next)\s*•\s*(?:ToC|Next|Previous)$")
# Static page feed, cached per host: [(page url, normalised page title)]
_PAGES: dict[str, list[tuple[str, str]]] = {}


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _page_tail(link: str) -> str:
    """The page slug of a /p/ link, without its .html suffix."""
    return re.sub(r"\.html?$", "", link.rsplit("/p/", 1)[-1], flags=re.IGNORECASE)


def _index_link(crawler: Any, label: str) -> str | None:
    """Novel index page of a label: its slug holds the label, or its title is the label."""
    if crawler.home_url not in _PAGES:
        data = crawler.scraper.get_json(
            f"{crawler.home_url}feeds/pages/default?alt=json&max-results=500"
        )
        pages: list[Any] = []
        for e in data.get("feed", {}).get("entry") or []:
            link = next(
                (x["href"] for x in e.get("link", []) if x.get("rel") == "alternate"),
                "",
            )
            if "/p/" in link:
                pages.append((link, _key(e.get("title", {}).get("$t", ""))))
        _PAGES[crawler.home_url] = pages
    want = _slug(label)
    pages = _PAGES[crawler.home_url]
    # Exact slug or title first; the substring match only when nothing matches exactly.
    for link, title in pages:
        if _slug(_page_tail(link)) == want or (title and title == _key(label)):
            return link
    for link, _ in pages:
        if f"-{want}-" in f"-{_slug(_page_tail(link))}-":
            return link
    return None


def _lines(soup: BeautifulSoup) -> list[str]:
    post = soup.select_one("div.post-body") or soup
    return [x.strip() for x in post.get_text("\n", strip=True).split("\n") if x.strip()]


def _value(lines: list[str], label: str) -> str:
    """Value of a "Label:" field, whether it sits on the same line or the next one."""
    for i, line in enumerate(lines):
        if line == label and i + 1 < len(lines):
            return lines[i + 1]
        if line.startswith(label + " "):
            return line[len(label) + 1 :].strip()
    return ""


def _author(lines: list[str]) -> str:
    """Value of the "Author" field: "Author: Name", or "Author" with ": Name" or "Name" on the next line."""
    for i, line in enumerate(lines):
        m = re.match(r"Author(?=\s*:|$)\s*:?\s*(.*)$", line)
        if m:
            value = m.group(1).strip()
            if not value and i + 1 < len(lines):
                value = lines[i + 1]
            return value.lstrip(":").strip()
    return ""


def _genres(lines: list[str]) -> list[str]:
    """Genres: one per line between "• N Volumes" and "Start Reading", else the comma list above
    "Table of Contents". R-18 stays in the list; parse_novel_extras turns it into is_adult."""
    vol_idx = next((i for i, x in enumerate(lines) if x.startswith("•")), None)
    stop = next((i for i, x in enumerate(lines) if x == "Start Reading"), None)
    if vol_idx is not None and stop is not None and vol_idx < stop:
        found = lines[vol_idx + 1 : stop]
    else:
        toc = next((i for i, x in enumerate(lines) if x.startswith("Table of Contents")), 0)
        line = lines[toc - 1].lstrip(":").strip() if toc > 0 else ""
        found = line.split(",") if "," in line and len(line) < 150 else []
    return [g.strip() for g in found if g.strip()]


def _clean_body(body: str) -> str:
    body = drop_matching(body, _HEADING_RE, max_length=150)
    return drop_matching(body, _NAV_RE, max_length=40)


class OneFourthAssedCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://one-fourthassed.blogspot.com/"]
    language = "en"
    body_selector = "div.post-body.entry-content, div.post-body"

    def label_title(self, label: str) -> str:
        """The index page's title: its last non-empty h1 (the first h1 is the blog name).
        Otherwise the template's cascade, which can read a post-title prefix such as "V4"."""
        link = _index_link(self, label)
        if link:
            heads = [h.get_text(" ", strip=True) for h in self.raw_soup(link).select("h1")]
            heads = [h for h in heads if h]
            if len(heads) >= 2:
                return heads[-1]
        return super().label_title(label)

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        link = _index_link(self, label)
        if not link:
            return
        soup = self.raw_soup(link)
        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            novel.cover_url = str(og["content"] or "")
        lines = _lines(soup)
        novel.author = _author(lines)
        novel.status = _STATUS.get(_value(lines, "Status:").lower(), NovelStatus.unknown.value)
        genres = _genres(lines)
        novel.is_adult = any(g.upper() in ("R-18", "R18") for g in genres)
        novel.tags = [g for g in genres if g.upper() not in ("R-18", "R18")]
        # Synopsis: after "Novel Summary" or "Summary" (a ":" line may follow), up to the support
        # notice, the genre line or the table of contents.
        head = next((i for i, x in enumerate(lines) if x in ("Novel Summary", "Summary")), None)
        if head is not None:
            start = head + 1
            if start < len(lines) and lines[start] == ":":
                start += 1
            end = next(
                (
                    i
                    for i, x in enumerate(lines)
                    if i >= start
                    and (
                        x.startswith(("If you like the series", "Table of Contents"))
                        or x == "Genre"
                    )
                ),
                None,
            )
            # The comma genre line can sit right above "Table of Contents": it is not blurb.
            if (
                end is not None
                and end - 1 > start
                and "," in lines[end - 1]
                and novel.tags
                and all(t in lines[end - 1] for t in novel.tags)
            ):
                end -= 1
            if end is None:
                end = min(len(lines), start + _MAX_SYNOPSIS_LINES)
                logger.warning(
                    "No synopsis end marker on %s; synopsis capped at %d lines",
                    link,
                    _MAX_SYNOPSIS_LINES,
                )
            novel.synopsis = "\n".join(lines[start:end])
        else:
            # No summary heading: the header text is not a synopsis.
            novel.synopsis = ""
            logger.warning("No synopsis heading on %s; synopsis left empty", link)

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        # Feed titles may start with the novel label ("Oni - V1 - Chapter 1").
        label_re = re.compile(rf"^{re.escape(self.novel_label())}\s*-\s*", re.IGNORECASE)
        # Feed order is publish order, which is what decides where an unnumbered chapter goes.
        feed: list[Any] = []  # [vol, num, title, chapter] in feed order
        numbered: list[Any] = []
        for ch in novel.chapters:
            title = label_re.sub("", re.sub(r"\s+", " ", ch.title).strip(), count=1)
            m = _NUMBERED.match(title)
            if m:
                row = [
                    int(m.group(1)),
                    int(m.group(2)),
                    f"Chapter {int(m.group(2))}",
                    ch,
                ]
                numbered.append(row)
            else:
                row = [None, None, title, ch]
            feed.append(row)
        numbered.sort(key=lambda r: (r[0], r[1]))
        # An unnumbered chapter takes the volume of the nearest numbered chapter before it in
        # feed order and is placed right after it; with none before it (the Prologue), it
        # goes first, in the first volume.
        first_vol = numbered[0][0] if numbered else 1
        front: list[Any] = []
        after: dict[int, list[Any]] = {}
        anchor = None
        for row in feed:
            if row[0] is not None:
                anchor = row
            elif anchor is None:
                row[0] = first_vol
                front.append(row)
            else:
                row[0] = anchor[0]
                after.setdefault(id(anchor), []).append(row)
        rows = front + [r for n in numbered for r in [n] + after.get(id(n), [])]
        novel.chapters = []
        for i, (vol, _, title, ch) in enumerate(rows, 1):
            ch.id = i
            ch.title = title
            ch.volume = vol
            novel.chapters.append(ch)
        novel.volumes = [Volume(id=v, title=f"Volume {v}") for v in sorted({r[0] for r in rows})]

    def download_chapter(self, chapter: Chapter) -> None:
        super().download_chapter(chapter)
        chapter.body = _clean_body(chapter.body or "")
