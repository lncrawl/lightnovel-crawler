"""Blleattl (blleattl.site) - Fictioneer theme.

``/stories/`` and ``/library/`` are 404 on this site, so browse uses the
WP REST type ``fcn_story`` (one or more pages of stories). Chapter rows
with a lock marker are skipped by the base template.
Chapter titles "<story> ch12" become "Chapter 12" and "ch32.1" becomes
"Chapter 32.1"; "Views: N" counter lines are removed from bodies. The synopsis is kept as plain paragraphs, and the
site's own account name is not used as the author.
"""

import re
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.templates.fictioneer import FictioneerTemplate

_CH = re.compile(r"\bch(\d+(?:\.\d+)?)\b", re.IGNORECASE)
_VIEWS = re.compile(r"^Views:\s*[\d,]+$")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


class BlleattlCrawler(FictioneerTemplate):
    base_url = ["https://blleattl.site/"]
    language = "en"
    has_mtl = False
    # story list comes from the WP REST fcn_story collection (see the template)
    rest_story_catalog = True

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        # an author equal to the site's account name (the domain label) is not a real author
        label = _norm((urlparse(self.scraper.origin).hostname or "").split(".")[0])
        author = _norm(novel.author or "")
        if len(author) >= 5 and label.startswith(author):
            novel.author = ""

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_summary(soup, novel)
        if novel.synopsis and "<" in novel.synopsis:
            text_soup = self.scraper.make_soup(novel.synopsis)
            novel.synopsis = "\n".join(
                t for t in (p.get_text(" ", strip=True) for p in text_soup.select("p")) if t
            )

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        for ch in novel.chapters:
            match = _CH.search(ch.title or "")
            if match:
                whole, _, frac = match.group(1).partition(".")
                ch.title = f"Chapter {int(whole)}" + (f".{frac}" if frac else "")

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        for el in list(soup.find_all(["p", "div", "span"])):
            if not el.find(["p", "div"]) and _VIEWS.match(el.get_text(" ", strip=True)):
                el.decompose()
        super().parse_chapter_body(soup, chapter)
