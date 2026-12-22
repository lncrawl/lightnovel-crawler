"""Dewdrop Library (dewdrop-library.online) - English translations on Fictioneer.

Novel pages live at ``/story/<slug>``; the paged listing is ``/all-stories/``
(the trailing slash matters, without it the paging URL breaks). Search works.

The synopsis opens with a label block (``Raw title:``, ``Author:``,
``Total Chapter:``, ``Update Schedule:``) and a "Raw Source" line linking to the
raw-source site (gongzicp.com). Labels and values can sit in separate tags, so
they are read as label / next-line pairs. The WordPress account is the translator
group and is recorded in ``translators``; the real author comes from the label
block. Chapter bodies start with a "TL: <name>" credit line and some end with a
store promo, both removed.
"""

import re
from typing import Any, Dict, List
from urllib.parse import urlparse

from lncrawl.core import Novel, PageSoup, SearchResult
from lncrawl.templates.fictioneer import FictioneerTemplate

# "Key: value" lines; a colon followed by "//" is a URL, not a label.
_LABEL = re.compile(r"^\s*([A-Za-z][A-Za-z ()/-]{1,30}?)\s*[:：](?!//)\s*(.*)$")
_LABEL_BLOCK = re.compile(
    r"^\s*(raw title|raw source|author|total chapters?|update schedule)\b",
    re.IGNORECASE,
)
_PROMO = re.compile(r"purchase (the )?complete translation", re.IGNORECASE)
_SOURCE_HOSTS = {"gongzicp": "Gongzicp"}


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
        # the value sits on the next line when the label is in its own tag
        if not value and i + 1 < len(lines) and not _LABEL.match(lines[i + 1]):
            value = lines[i + 1].strip()
        found.setdefault(key, value)
    return found


class DewdropLibraryCrawler(FictioneerTemplate):
    base_url = ["https://dewdrop-library.online/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".chapter__support", ".chapter__footer"])
        # "TL: Hua" credit paragraph at the top and store promo at the end
        patterns = [
            r"^\s*TL:\s*[^\n]{1,40}$",
            r"You can purchase (the )?complete translation",
        ]
        self.cleaner.bad_tag_text_pairs.update({"p": patterns, "blockquote": patterns})

    def parse_cards(self, soup: PageSoup) -> List[SearchResult]:
        # Listing pages repeat some stories and include an empty placeholder
        # card; the template dedupes across pages but not within one page.
        out, seen = [], set()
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

        # Real author from the label block; never the WP translator account.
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
        """Blurb only: no label block, source line, promo, rules or leading headings."""
        seen_blurb = False
        # labels sit in p, h5 or h6 depending on the novel; walk the top level
        for el in list(summary.find_all(recursive=False)):
            text = el.get_text(" ", strip=True)
            if (
                el.name == "hr"
                or _LABEL_BLOCK.match(text)
                or _PROMO.search(text)
                or el.find("a", href=re.compile(r"gongzicp|novelupdates", re.IGNORECASE))
            ):
                el.decompose()
                continue
            if el.name in ("h1", "h2", "h3", "h4", "h5", "h6") and not seen_blurb:
                el.decompose()
                continue
            if text:
                seen_blurb = True
        return summary
