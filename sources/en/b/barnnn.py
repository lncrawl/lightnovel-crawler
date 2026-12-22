"""barnnn.blogspot.com (Barnnn's Translations): English fan translations, Blogger.

Novels are the labels that have a novel page (``/p/<slug>.html``): the page
the label's posts link to, or one with the label's slug. Type and media labels
(Japanese, Short Stories, Voice Drama, ...) are excluded by ``excluded_label_re``.
The novel page gives author, translation status, synopsis and cover.
Posts are titled "<Novel> - Chapter N" (or "<Novel>: ..."): the prefix is
dropped from chapter titles, and so is a leading "Volume N, ". Navigation lines
and the repeated "Chapter N" heading are removed from bodies.
Without a "Synopsis" line, the blurb is the prose after the page's header fields.
"""

from __future__ import annotations

import re

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

# Header fields of a novel page (site labels, not data); the blurb follows the last one.
_FIELD = re.compile(
    r"^(?:Author|Illustrator|Original Material|Publisher|Publishing Label|Status(?: in COO)?|Translation Progress)\b[^:]*:",
    re.IGNORECASE,
)
# Store and support notes between the header and the blurb.
_NOTE = re.compile(
    r"official (?:release|translation)|available (?:now|physically|digitally)|^(?:link|read more)$",
    re.IGNORECASE,
)
_BLURB_STOP = {"Chapters", "Contents", "Table of Contents", "Translation Progress"}
_NAV = re.compile(
    r"^\W*(Last Chapter\s*\|\s*TOC\s*\|\s*Next Chapter|Previous Chapter|Next Chapter|Table of Contents)\W*$",
    re.IGNORECASE,
)


def _blurb(lines: list[str]) -> str:
    """The prose after the last header field, up to the contents list. Lines
    under 25 characters (media lists, buttons) and "*" notes are dropped."""
    fields = [k for k, x in enumerate(lines[:40]) if _FIELD.match(x)]
    if not fields:
        return ""
    start = fields[-1] + 1
    stop = min(len(lines), start + 60)
    end = next((k for k in range(start, stop) if lines[k] in _BLURB_STOP), stop)
    keep = [
        x
        for x in lines[start:end]
        if len(x) >= 25 and not x.startswith("*") and not _NOTE.search(x)
    ]
    return "\n".join(keep)


def _heading(title: str) -> re.Pattern[str]:
    """A body line that repeats the chapter title: the title without a trailing
    parenthesis, then end of line or a separator."""
    core = re.sub(r"\s*\(.*\)$", "", title.strip())
    return re.compile(rf"^{re.escape(core)}\s*(?:[:\-–—]|$)", re.IGNORECASE)


class BarnnnCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://barnnn.blogspot.com/"]
    language = "en"
    excluded_label_re = re.compile(r"^(?:japanese|voice drama|short stor(?:y|ies))$", re.IGNORECASE)

    def _page(self, label: str) -> str | None:
        """The label's novel page slug: the page its posts link, else the page
        with the label's slug (Cross Road's posts link no page)."""
        slug = self.novel_page_slug(label)
        if slug:
            return slug
        key = slugify(label) + ".html"
        return key if key in self.pages() else None

    def list_labels(self) -> list[str]:
        return [t for t in super().list_labels() if self._page(t)]

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        prefix = re.compile(rf"^\s*{re.escape(novel.title)}\s*[-–:]\s*", re.IGNORECASE)
        for c in novel.chapters:
            c.title = re.sub(r"^Volume\s+\d+,\s*", "", prefix.sub("", c.title)).strip()
        slug = self._page(label)
        if not slug:
            return
        soup = self.raw_soup(f"{self.home_url}p/{slug}")
        body = soup.select_one("div.post-body") or soup.select_one("div.post")
        if body is None:
            return
        flat = re.sub(r"\s+", " ", body.get_text(" ", strip=True))
        m = re.search(
            r"Author:\s*(.+?)\s+(?:Illustrator|Publisher|Publishing Label|Status|Translation|Synopsis|Genre"
            r"|Original Material|Originally|Web Novel|Please Support)",
            flat,
        )
        if m:
            name = re.sub(r"\s*\(\s*", " (", re.sub(r"\s+\)", ")", m.group(1)))
            novel.author = name.strip()
        st = re.search(
            r"\bStatus(?: in COO)?:?\s+(Ongoing|Completed|Complete|Hiatus)\b",
            flat,
            re.IGNORECASE,
        )
        if st:
            novel.status = (
                NovelStatus.completed.value
                if st.group(1).lower().startswith("complet")
                else NovelStatus.ongoing.value
            )
        prog = re.search(
            r"Translation Progress:?\s*(?:(\d+)\s*/\s*(\d+)|(Complete[d]?|Ongoing|Hiatus)\b)",
            flat,
            re.IGNORECASE,
        )
        if prog and prog.group(1):
            done = int(prog.group(1)) >= int(prog.group(2))
            novel.status = NovelStatus.completed.value if done else NovelStatus.ongoing.value
        elif prog:
            word = prog.group(3).lower()
            novel.status = (
                NovelStatus.completed.value
                if word.startswith("complet")
                else NovelStatus.ongoing.value
                if word == "ongoing"
                else NovelStatus.hiatus.value
            )
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]
        if "Synopsis" in lines:
            start = lines.index("Synopsis") + 1
            stop = {"Chapters", "Contents", "Table of Contents", "Translation Progress"}
            end = next(
                (k for k in range(start, min(len(lines), start + 30)) if lines[k] in stop),
                None,
            )
            text = "\n".join(lines[start : end if end is not None else start + 30]).strip()
            if text:
                novel.synopsis = text
        else:
            novel.synopsis = _blurb(lines)
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            novel.cover_url = str(og["content"] or "")

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        # The post repeats its title as the first line; the downloader adds its own heading.
        first = next((s for s in body.find_all(string=True) if s.strip()), None)
        if first is not None and _heading(chapter.title).match(first.strip()):
            first.replace_with("")
        for node in body.find_all(string=True):
            if _NAV.match(node.strip() or "x"):
                node.replace_with("")
        chapter.body = self.cleaner.extract_contents(body)
        return
