"""Turtle Raine (turtleraine.com) - human English translations on Fictioneer.

Novel pages live at ``/story/<slug>/``. ``/stories/`` redirects to the
homepage, so the catalogue comes from the WP REST listing
(``wp-json/wp/v2/fcn_story``); the homepage pages are the fallback.

The story synopsis opens with a label block (``Raw Title:``, ``Author:``,
``Raw Link:``, ``Chapters:``) that holds the real author, the raw title and the
raw-source link. The WordPress account on the page is the translator (the
copyright notice names the translator as "Translations by ..."). The label
block is removed from the synopsis, and so are the translator notes that
follow the blurb (after the first separator).
"""

import re
from typing import Any, Dict, List
from urllib.parse import urlparse

from lncrawl.core import Novel, PageSoup, SearchResult
from lncrawl.templates.fictioneer import FictioneerTemplate

# "Key: value" lines; a colon followed by "//" is a URL, not a label.
_LABEL = re.compile(r"^\s*([A-Za-z][A-Za-z ()/-]{1,30}?)\s*[:：](?!//)\s*(.*)$")
_META_LABEL = re.compile(
    r"^\s*(raw title|author|raw link|original link|chapters?|total chapters?)\s*:",
    re.IGNORECASE,
)
_SYNOPSIS_LABEL = re.compile(r"^\s*synopsis\s*:?\s*$", re.IGNORECASE)
_TRANSLATED_BY = re.compile(r"Translations? by\s+([^.\n]+)", re.IGNORECASE)
_SOURCE_HOSTS = {"jjwxc": "JJWXC"}


def _labels(summary: PageSoup) -> Dict[str, Any]:
    """Return {lowercase key: value} for label lines in a synopsis block."""
    lines = [x.strip() for x in summary.get_text("\n", strip=True).split("\n")]
    lines = [x for x in lines if x]
    found: Dict[str, Any] = {}
    for i, line in enumerate(lines):
        match = _LABEL.match(line)
        if not match:
            continue
        key = match.group(1).strip().lower()
        value = match.group(2).strip()
        # value may sit on the next line when the label is in its own tag
        if not value and i + 1 < len(lines) and not _LABEL.match(lines[i + 1]):
            value = lines[i + 1].strip()
        found.setdefault(key, value)
    return found


class TurtleRaineCrawler(FictioneerTemplate):
    base_url = ["https://turtleraine.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(
            [
                ".sharedaddy",
                ".sd-block",
                ".jetpack-likes-widget-wrapper",
                ".chapter__support",
                ".chapter__footer",
            ]
        )

    def parse_cards(self, soup: PageSoup) -> List[SearchResult]:
        # Listing pages repeat some stories and include an empty placeholder
        # card; the template dedupes across pages but not within one page.
        out: List[SearchResult] = []
        seen = set()
        origin = self.scraper.origin.rstrip("/")
        for result in super().parse_cards(soup):
            if not result.title or result.url in seen or result.url == origin:
                continue
            seen.add(result.url)
            out.append(result)
        return out

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_summary(soup, novel)
        summary = self._summary(soup)
        labels = _labels(summary) if summary else {}

        # Real author from the label block; never the WP account.
        novel.author = labels.get("author", "")

        raw_title = labels.get("raw title", "")
        if raw_title:
            novel.alternative_titles = [raw_title]

        if summary:
            for a in summary.select("a[href]"):
                host = urlparse(a["href"]).netloc.lower()
                for key, name in _SOURCE_HOSTS.items():
                    if key in host:
                        novel.original_publisher = name
            novel.synopsis = self.cleaner.extract_contents(self._synopsis_only(summary))

    def parse_translators(self, soup: PageSoup, novel: Novel) -> None:
        notice = soup.select_one(".story__copyright-notice")
        match = _TRANSLATED_BY.search(notice.get_text(" ", strip=True)) if notice else None
        if match and match.group(1).strip():
            novel.translators = [match.group(1).strip()]
        else:
            accounts = [
                a.get_text(" ", strip=True) for a in soup.select(".story__identity-meta a.author")
            ]
            novel.translators = list(dict.fromkeys(a for a in accounts if a))

    def _summary(self, soup: PageSoup) -> PageSoup:
        """A fresh copy of the story summary node, or an empty soup."""
        if self.summary_html:
            return self.scraper.make_soup(self.summary_html).select_one(".story__summary")
        return soup.select_one(".story__summary")

    @staticmethod
    def _synopsis_only(summary: PageSoup) -> PageSoup:
        """Blurb only: no label block, heading, share widgets or translator notes."""
        for el in summary.select(".sharedaddy, .sd-block, .jetpack-likes-widget-wrapper"):
            el.decompose()
        kept, cut = False, False
        for el in list(summary.find_all(recursive=False)):
            if cut:
                el.decompose()
                continue
            text = el.get_text(" ", strip=True)
            if el.name == "hr":
                # the first separator after the blurb starts the translator notes
                cut = kept
                el.decompose()
                continue
            if el.name == "blockquote" or _SYNOPSIS_LABEL.match(text) or _META_LABEL.match(text):
                el.decompose()
                continue
            if text:
                kept = True
        return summary
