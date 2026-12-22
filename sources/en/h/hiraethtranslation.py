"""hiraethtranslation.com (Hiraeth Translation) — English translations of Chinese/Korean novels.

Madara theme with a translation-group layer (``MadaraTLTemplate``). Novels are
served at ``/novel/<slug>/``; the chapter list comes from
``POST /novel/<slug>/ajax/chapters/``, grouped into volumes (``li.parent``).
Free rows carry ``free-chap``; advance rows ("Released on ...") are locked and
skipped and counted in the log.

Cleaning: the ``.chapter-warning`` notice box (site banners such as "One chapter
unlocks every wednesday" or "PM me on Discord") is removed, and so are any
Ko-fi / "System Notification" / "review on NU" paragraphs. Type labels ("Novel",
"Web Novel CN") are dropped from the tags.
"""

import logging
import re

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

# Type labels shown as genre/tag chips, not real tags.
_TYPE_LABEL = re.compile(
    r"^((web ?novels?|light novels?|novels?)(\s+(cn|kr|jp|en))?|cn|kr|jp|en)$",
    re.IGNORECASE,
)
# Site promo paragraphs (scoped flags so the pattern can join the cleaner's regex).
_PROMO_TEXT = r"(?i:ko-?fi|system notification|support us on|review (?:it |this )?(?:on|at) nu\b)"


class HiraethTranslationCrawler(MadaraTLTemplate):
    base_url = ["https://hiraethtranslation.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".chapter-warning"])
        self.cleaner.bad_tag_text_pairs.update({"p": _PROMO_TEXT})

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        novel.tags = [t for t in novel.tags if not _TYPE_LABEL.match(t)]
        novel.genres = [t for t in novel.genres if not _TYPE_LABEL.match(t)]
