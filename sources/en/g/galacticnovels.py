"""Galactic Novels (galacticnovels.com) — English web novels (LitRPG, sci-fi).

Stock Fictioneer site: stories at ``/story/<slug>/``, listing at ``/stories/``.
Chapters are grouped by access: "Unassigned" (free) and "Patreon" (early
access, shown with a lock icon). Locked chapters are skipped and counted by
the template.

The real author is written in the blurb as an ``Author:`` line, which the
template parses. The WordPress author is the site name ("Galactic Novels") and
is never used. A blurb line "This book is also known as ‘…’" becomes the
alternative titles.
"""

import re

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.templates.fictioneer import FictioneerTemplate

_SITE_NAMES = {"galactic novels"}
_ALSO_KNOWN = re.compile(r"\balso known as\b", re.IGNORECASE)
_QUOTED = re.compile(r"[‘“'\"]([^’”'\"]+)[’”'\"]")
# site promo the theme inserts at the top of some chapters, e.g. ch. 1 of
# Monsters Are Coming: "[Latest news: …]". Not part of the story text.
_SITE_NOTICE = re.compile(r"^\[latest news:", re.IGNORECASE)
# site boilerplate appended to the blurb: release schedule and Patreon reminder
_SITE_BLURB_NOTE = re.compile(r"^(release schedule|reminder|update schedule):", re.IGNORECASE)
_DASHES = re.compile(r"^[—–\-\s]*$")


class GalacticNovelsCrawler(FictioneerTemplate):
    base_url = ["https://galacticnovels.com/"]
    language = "en"

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        if (novel.author or "").strip().lower() in _SITE_NAMES:
            novel.author = ""

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_summary(soup, novel)
        if not novel.synopsis:
            return
        text_soup = self.scraper.make_soup(novel.synopsis)
        root = text_soup.body or text_soup

        for p in list(root.find_all("p")):
            text = p.get_text(" ", strip=True)
            if _SITE_BLURB_NOTE.search(text):
                p.decompose()
            elif text.lower().startswith("author:"):
                # drop the "Author: …" line; the blurb follows a <br>
                p_tag = p.tag
                if p_tag is not None:
                    for node in list(p_tag.children):
                        if getattr(node, "name", None) == "br":
                            node.extract()
                            break
                        node.extract()
                if not p.get_text(strip=True):
                    p.decompose()
            elif _ALSO_KNOWN.search(text):
                for title in _QUOTED.findall(text):
                    title = title.strip()
                    if title and title not in novel.alternative_titles:
                        novel.alternative_titles.append(title)
                p.decompose()

        # drop separator dashes left dangling at the end of the blurb
        for p in reversed(root.find_all("p")):
            if _DASHES.match(p.get_text(" ", strip=True)):
                p.decompose()
            else:
                break

        # plain text, one line per paragraph: no literal <p> tags in the synopsis
        blocks = [
            re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip() for p in root.find_all("p")
        ]
        if not any(blocks):
            blocks = [line.strip() for line in root.get_text("\n").split("\n")]
        novel.synopsis = "\n".join(b for b in blocks if b)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        for p in list(soup.find_all("p")):
            if _SITE_NOTICE.search(p.get_text(" ", strip=True)):
                p.decompose()
        super().parse_chapter_body(soup, chapter)
