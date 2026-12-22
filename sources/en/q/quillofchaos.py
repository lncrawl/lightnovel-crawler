"""quillofchaos.com (Quill of Chaos) — English translations, Blogger.

One label = one novel ("ATPCN - Chapter N"). Catalog, novel page and chapter
bodies are shared in ``lncrawl.templates.blogger.BloggerKofiTemplate``. The site
shows no author, translator or tags, so none are set.

Early access: a locked post has "Get instant access to all chapters now." in the
translator's aside, and its full text is still served. Locked posts are skipped
and counted in the log. A free post can carry a Ko-fi promo in the same aside
("... to all the chapters now."); that is not a lock. A novel whose posts are all
locked stays in search: ``parse_toc`` logs it and returns 0 chapters.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from lncrawl.core.models import Novel
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerKofiTemplate

logger = logging.getLogger(__name__)

#: explicit-content wording in a novel's title or synopsis
_ADULT_RE = re.compile(r"erotic|lewd|smut|nsfw|r-?18", re.IGNORECASE)
#: the early-access line of a locked post (not "all the chapters", which is free)
_GATE_RE = re.compile(r"instant access to all chapters\b", re.IGNORECASE)


class QuillOfChaosCrawler(BloggerKofiTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://www.quillofchaos.com/"]
    language = "en"

    def _scan_entry(self, content: str) -> tuple[Any, ...]:
        """(is early access, chapter heading) for one full-content feed entry: the
        early-access line in the translator's aside, or the template's text check."""
        soup = self.raw_make_soup(content)
        locked = any(
            _GATE_RE.search(p.get_text(" ", strip=True))
            for p in soup.select("aside.chapter__footnotes .chapter__promo")
        )
        if not locked and self.locked_re:
            locked = bool(self.locked_re.search(soup.get_text(" ", strip=True)))
        heading = soup.select_one("h2.chapter__title")
        return locked, (heading.get_text(" ", strip=True) or None) if heading else None

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        try:
            super().parse_toc(soup, novel)
        except LNException as exc:
            if "No free posts" not in str(exc):
                raise
            label = self.novel_label()
            logger.warning("%s: every post is early access; no readable chapters", label)

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        super().parse_novel_extras(novel, label)
        text = f"{novel.title or ''}\n{novel.synopsis or ''}"
        novel.is_adult = bool(_ADULT_RE.search(text))
