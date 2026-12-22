"""Fly on the Walls (flyonthewalls.blog) — English translations of Korean BL novels.

Fictioneer WordPress theme. The catalog is the WP REST ``fcn_story`` collection
(the homepage shows only a slice). Story page: ``/story/<slug>/``. The author is
the byline the page shows (a WordPress account name); an explicit "Author:"
line in the blurb overrides it. Rows with ``_premium`` / ``_password`` / a lock
icon are skipped and counted; the scheduled ``_future`` rows are skipped by the
base. The rating span on the story page sets ``is_adult``.
"""

import re
from typing import Any

from bs4.element import NavigableString

from lncrawl.core import Novel, NovelStatus, PageSoup
from lncrawl.templates.fictioneer import FictioneerTemplate

_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "on hiatus": NovelStatus.hiatus.value,
}
# Rating and warning labels that appear among the genre pills.
_RATING_TAGS = {"adult", "mature", "18+"}
# A labelled metadata line in the blurb ("Tags:", "Background/Genre:",
# "Story Keywords:"). It and everything after it is site metadata.
_LABEL = re.compile(
    r"^\s*(?:Background\s*/\s*)?(?:Story\s+)?(?:Genre|Keywords?|Tags?|Setting)\s*[:：]",
    re.IGNORECASE | re.MULTILINE,
)


def _is_keyword_line(text: str) -> bool:
    """True for an unlabeled tag list such as 'a、b, c、d'."""
    items = [x.strip() for x in re.split(r"[、,，]", text) if x.strip()]
    return (
        len(items) >= 3
        and all(len(x.split()) <= 6 for x in items)
        and not re.search(r"[.!?。！？…”\"]", text)
    )


def _cut_at_label(summary: PageSoup) -> None:
    """Remove the first labelled metadata line and everything after it."""
    root = summary.tag
    if root is None:
        return
    for node in root.find_all(string=True):
        match = _LABEL.search(str(node))
        if not match:
            continue
        head = re.sub(r"[\s∞⋆*~=_·•-]+$", "", str(node)[: match.start()])
        text_node = NavigableString(head)
        node.replace_with(text_node)
        walk: Any = text_node
        while walk is not None and walk is not root:
            parent = walk.parent
            for sibling in list(walk.next_siblings):
                sibling.extract()
            walk = parent
        return


class FlyOnTheWallsCrawler(FictioneerTemplate):
    base_url = ["https://flyonthewalls.blog/"]
    language = "en"
    # The homepage lists only a slice of the catalog; the REST collection has all.
    rest_story_catalog = True

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".jp-relatedposts", ".wordads-tag"])

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        summary = soup.select_one(self.novel_synopsis_selector)
        if summary:
            self._trim_synopsis(summary)
        super().parse_summary(soup, novel)

    @staticmethod
    def _trim_synopsis(summary: PageSoup) -> None:
        for junk in summary.select(".jp-relatedposts, .wordads-tag, .code-block, script, style"):
            junk.decompose()
        _cut_at_label(summary)
        # drop trailing divider paragraphs such as "∞ ∞ ∞"
        tail = summary.find_all(True, recursive=False)
        while tail and re.fullmatch(r"[\s∞⋆*~=_·•\-]*", tail[-1].get_text("", strip=True)):
            tail.pop().decompose()
        tail = summary.find_all(True, recursive=False)
        while tail and _is_keyword_line(tail[-1].get_text(" ", strip=True)):
            tail.pop().decompose()

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_tags(soup, novel)
        novel.tags = [t for t in novel.tags if t.lower() not in _RATING_TAGS]

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_genres(soup, novel)
        novel.genres = [t for t in novel.genres if t.lower() not in _RATING_TAGS]

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        for el in soup.select(".story__status, .story__meta-item"):
            key = el.get_text(" ", strip=True).lower()
            if key in _STATUS:
                novel.status = _STATUS[key]
                return
        super().parse_status(soup, novel)
