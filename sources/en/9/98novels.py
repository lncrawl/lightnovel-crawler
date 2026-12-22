"""98Novels (98novels.com) — English translations on Fictioneer.

The site's hcdn passive JS challenge is handled by the scraper.

Stories live at ``/story/<slug>/``, the listing at ``/stories/``. The synopsis
opens with a label block (``Title:`` = raw Chinese title, ``Author:``,
``Total Chapters:``, ``Description:``): the labels are read into fields and the
rest is the blurb. ``Original Title:`` (raw Chinese/Japanese title) becomes an
alternative title; the WordPress byline account is recorded as the translator
since the real author is in the ``Author:`` label. Support boilerplate ("Support
me on Kofi", "(1Ch/Kofi)", "Novel Updates") is dropped. Story pages split
chapters into groups (e.g. "1. Prologue", "2. Smiling Gas"), which become
volumes. Chapter bodies carry AdSense slots, removed.
"""

from html import escape
import re
from typing import Dict, List, Tuple

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.fictioneer import FictioneerTemplate

_KNOWN_LABELS = {
    "title",
    "original title",
    "raw title",
    "author",
    "translator",
    "total chapters",
    "total chapter",
    "status in coo",
    "description",
}
_LABEL = re.compile(r"^\s*([A-Za-z][A-Za-z ]{0,30}?)\s*[:：]\s*(.*)$")
_BOILERPLATE = re.compile(
    r"ko-?fi|patreon|support me|^novel updates$|^\(\d+\s*ch|^summary:?$", re.IGNORECASE
)
_BLANK = re.compile(r"^[\s\-–—]*$")


class NovelsCrawler98(FictioneerTemplate):
    base_url = ["https://98novels.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".adsbygoogle", "[class*='code-block']"])

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        # without a story thumbnail, og:image is the site header graphic
        if soup.select_one(".story__thumbnail"):
            super().parse_cover(soup, novel)

    def _split_summary(self) -> Tuple[Dict[str, str], List[str]]:
        """Return ({lowercase label: value}, [blurb paragraphs])."""
        raw = self.summary_html or ""
        if not raw:
            return {}, []
        soup = self.scraper.make_soup(raw)
        lines = [x.strip() for x in soup.get_text("\n", strip=True).split("\n")]
        lines = [x for x in lines if x]
        labels: Dict[str, str] = {}
        blurb: List[str] = []
        i = 0
        while i < len(lines):
            line = lines[i]
            i += 1
            match = _LABEL.match(line)
            if match and match.group(1).strip().lower() in _KNOWN_LABELS:
                key = match.group(1).strip().lower()
                value = match.group(2).strip()
                # the value sits on the next line when the label has its own tag
                if (
                    not value
                    and key != "description"
                    and i < len(lines)
                    and not _LABEL.match(lines[i])
                ):
                    value = lines[i]
                    i += 1
                if key == "description":
                    if value:
                        blurb.append(value)
                    continue
                labels.setdefault(key, value)
            elif _BOILERPLATE.search(line) or _BLANK.match(line):
                continue
            else:
                blurb.append(line)
        return labels, blurb

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_summary(soup, novel)
        labels, blurb = self._split_summary()
        novel.author = labels.get("author", "")
        for key in ("title", "original title", "raw title"):
            alt = labels.get(key, "").strip()
            if alt and alt != novel.title and alt not in novel.alternative_titles:
                novel.alternative_titles.append(alt)
        if self.summary_html:
            novel.synopsis = "".join(f"<p>{escape(p)}</p>" for p in blurb)

    def parse_translators(self, soup: PageSoup, novel: Novel) -> None:
        byline = [
            a.get_text(" ", strip=True) for a in soup.select(".story__identity-meta a.author")
        ]
        novel.translators = list(dict.fromkeys(a for a in byline if a and a != novel.author))
