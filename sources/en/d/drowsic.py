"""Drowsic (drowsic.com) — English translated stories on Fictioneer.

Fictioneer markup: stories at ``/story/<slug>/``, catalogue at
``/projects/`` ("Stories 28", paginated as ``/projects/page/N/``).
Both sampled novels have one main chapter group of ``_publish`` rows
(9 and 61 chapters, no lock icon, no ``_password`` row) plus a separate
``_premium-tab`` group holding a single ``_empty`` row ("No premium
chapters scheduled."). The template skips and logs any ``_premium`` /
``_password`` / locked row wherever it appears and never fetches
premium links; the empty premium tab yields no volume.

The ``a.author`` identity link on both sampled novels is the sole
posting account (uploader/translator), not the original author, so
it goes to ``translators`` and ``novel_author`` stays empty unless
the blurb carries an ``Author:`` line. No taxonomies are shown
(``_no-tax`` header), so genres/tags stay empty as the site gives
them; status is parsed from ``.story__status`` by the template.
"""

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.fictioneer import FictioneerTemplate


class DrowsicCrawler(FictioneerTemplate):
    base_url = ["https://drowsic.com/"]
    language = "en"

    def parse_translators(self, soup: PageSoup, novel: Novel) -> None:
        # the template took the WP posting account as the author; it is
        # the uploader/translator, not the original author
        byline = list(
            dict.fromkeys(
                a.get_text(" ", strip=True)
                for a in soup.select(self.novel_author_selector)
                if a.get_text(" ", strip=True)
            )
        )
        novel.translators = byline
        parts = [p.strip() for p in (novel.author or "").split(",") if p.strip()]
        if parts and all(p in byline for p in parts):
            # author came only from the byline; a blurb ``Author:`` line stays
            novel.author = ""
