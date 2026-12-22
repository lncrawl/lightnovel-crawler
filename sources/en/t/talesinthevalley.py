"""Tales in the Valley (talesinthevalley.com) - English web-fiction on Fictioneer.

Novel pages live at ``/story/<slug>/``, chapters at ``/chapter/<slug>/`` and
the paged listing at ``/stories/`` (default template paths). Chapter rows of
the ``_premium`` tab are paid (coin price shown on the row) and are skipped by
the template with a log line.

The only byline on the story page is a WordPress account (the uploader); no
separate author credit is shown, so the account goes to ``translators`` and
``novel_author`` stays empty rather than naming the uploader as the author.
The synopsis drops its "Novel Synopsis:" label and the "Other Stories You May
Like" widget.
"""

import re
from typing import List

from lncrawl.core import Novel, PageSoup, SearchResult
from lncrawl.templates.fictioneer import FictioneerTemplate

_SYNOPSIS_LABEL = re.compile(r"^\s*(novel\s+)?synopsis\s*:?\s*$", re.IGNORECASE)
_SYNOPSIS_PREFIX = re.compile(r"^\s*(novel\s+)?synopsis\s*:\s*", re.IGNORECASE)


class TalesInTheValleyCrawler(FictioneerTemplate):
    base_url = ["https://talesinthevalley.com/"]
    language = "en"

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
        # The template took the WP account as the author; it is the uploader.
        accounts = [
            a.get_text(" ", strip=True) for a in soup.select(".story__identity-meta a.author")
        ]
        novel.author = ""
        novel.translators = list(dict.fromkeys(a for a in accounts if a))
        summary = self._summary(soup)
        if summary:
            novel.synopsis = self.cleaner.extract_contents(self._synopsis_only(summary))

    def _summary(self, soup: PageSoup) -> PageSoup:
        """A fresh copy of the story summary node, or an empty soup."""
        if self.summary_html:
            return self.scraper.make_soup(self.summary_html).select_one(".story__summary")
        return soup.select_one(".story__summary")

    @staticmethod
    def _synopsis_only(summary: PageSoup) -> PageSoup:
        """Blurb only: drop the widget and the label, keep the text."""
        for el in summary.select(".related-stories-block, [class*=related-stories]"):
            el.decompose()
        for el in list(summary.find_all(recursive=False)):
            text = el.get_text(" ", strip=True)
            if _SYNOPSIS_LABEL.match(text) or (el.name == "p" and not text):
                el.decompose()
                continue
            # the blurb sometimes starts with "Synopsis: " in the same paragraph
            el_tag = el.tag
            if el_tag is not None:
                for s in el_tag.find_all(string=True):
                    if _SYNOPSIS_PREFIX.match(str(s)):
                        s.replace_with(_SYNOPSIS_PREFIX.sub("", str(s), count=1))
                        break
        return summary
