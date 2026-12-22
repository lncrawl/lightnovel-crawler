"""VolareReads (volarereads.com) — English BL novels on Fictioneer.

Stock Fictioneer markup: stories at ``/story/<slug>/``, catalogue at
``/stories/``, chapters in one ``all_chapters`` group. The two sampled
novels (139 and 72 chapters) are all ``_publish`` rows — no ``_premium``,
``_password`` or lock icon anywhere, despite the site-wide Buy Coins
menu. The template still skips and logs any restricted row wherever it
appears, and premium links are never fetched.

The sampled story pages carry no author link (``by`` with no ``a.author``), so
their author stays empty; where the byline is the site account (``Volare``,
``/author/volare/``) it is dropped instead of stored as the author — a blurb
``Author:`` line already parsed by the template is kept. No taxonomies
(``_no-tax`` header) are shown, so genres/tags stay empty as the site gives
them. The cover thumbnail sits inside the summary, so it is dropped from the
synopsis (the cover itself is kept as ``novel_cover``). Each blurb ends with a
``Raw Novel Name: ...`` line: the original title, moved to
``alternative_titles``.

"MTL" on the site is only an external menu link to another site
(``mtlblnovels.com``); no sampled story or chapter page carries an MTL label
for its own content.
"""

import html
import re

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.fictioneer import FictioneerTemplate

_RAW_TITLE = re.compile(
    r"<p[^>]*>\s*Raw Novel Name\s*:\s*(.*?)</p>\s*",
    re.IGNORECASE | re.DOTALL,
)


class VolareReadsCrawler(FictioneerTemplate):
    base_url = ["https://volarereads.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        # the cover figure lives inside .story__summary on this site;
        # it is the novel cover, not part of the blurb
        self.cleaner.bad_css.update([".story__thumbnail"])

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_summary(soup, novel)
        # the site account is not a real author; a blurb ``Author:`` line
        # has already replaced it in the template, so only the account is dropped
        if (novel.author or "").strip().lower() == "volare":
            novel.author = ""
        synopsis = novel.synopsis or ""
        match = _RAW_TITLE.search(synopsis)
        if match:
            title = html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()
            if title:
                novel.alternative_titles = [title]
            novel.synopsis = _RAW_TITLE.sub("", synopsis, count=1)
