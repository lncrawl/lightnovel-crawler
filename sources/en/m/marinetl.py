"""MarineTL (marinetl.xyz) — English web novels (cultivation, xianxia).

WP Fictioneer child theme. The REST API answers 401 (rest_insufficient_permission),
so everything comes from HTML. The scraper handles the site's hcdn passive
JS challenge.

- Stories at ``/story/<slug>/``, listing at ``/stories/``.
- Chapter rows ``li._password`` (about 5% of rows) are password-protected and
  skipped and counted by the template.
- Chapter titles are like "<novel> C01" and "<novel> C287 (Jan 18th)"; they are
  reduced to the chapter label ("C01", "C287").
- Each chapter body carries ``div.marinetl-chapter-ad`` blocks, removed here.
- No author is shown on the story page, so ``novel_author`` stays empty.
"""

import re

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.fictioneer import FictioneerTemplate

# "<novel name> C287 (Jan 18th)" -> "C287"
_CHAPTER_LABEL = re.compile(r"^.*?\b(C\d+)\s*(?:\([^)]*\))?$")


class MarineTLCrawler(FictioneerTemplate):
    base_url = ["https://marinetl.xyz/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.add(".marinetl-chapter-ad")

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        for chapter in novel.chapters:
            match = _CHAPTER_LABEL.match(chapter.title or "")
            if match:
                chapter.title = match.group(1)
