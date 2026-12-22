"""Novelib (novelib.com) — English translations of Asian web novels.

Fictioneer WordPress theme. Catalog: ``/browse/`` (cards, ``/browse/page/N/``).
Story page: ``/story/<slug>/`` with every chapter row in the HTML; rows of
the premium tab (``_premium``, lock icon) are paid and skipped and counted.
Author and status come from ``.story-author-meta`` / ``.story-status-meta``;
the adult flag is the "Adult" genre pill. The synopsis is the blurb only:
the "Genre/Setting", "Keywords", character and "Read at" blocks that follow
it in the same element are cut before the base extracts it.
"""

import re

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
_RATING_TAGS = {"adult", "mature", "everyone", "teen", "18+"}
# First paragraph of the synopsis block that is not part of the blurb.
_SYNOPSIS_END = re.compile(
    r"^\s*(Genre/Setting|Keywords|Top \(|Bottom \(|Sub-Bottom|Recommended for|Key Quote|Read at|Tags?\s*:)",
    re.IGNORECASE,
)


def _is_keyword_line(text: str) -> bool:
    """True for an unlabeled tag list such as 'a、b, c、d'."""
    items = [x.strip() for x in re.split(r"[、,，]", text) if x.strip()]
    return (
        len(items) >= 3
        and all(len(x.split()) <= 6 for x in items)
        and not re.search(r"[.!?。！？…”\"]", text)
    )


def _strip_trailing_keywords(summary: PageSoup) -> None:
    """Drop a 'a、b、c' keyword list that ends the blurb's last paragraph."""
    last = summary.find_all(True, recursive=False)
    if not last:
        return
    last_tag = last[-1].tag
    if last_tag is None:
        return
    texts = last_tag.find_all(string=True)
    if not texts:
        return
    node = texts[-1]
    match = re.search(r"(?:^|[.!?。！？”\s])([^.!?。！？”]*、[^.!?。！？”]*)$", str(node))
    if match and _is_keyword_line(match.group(1)):
        node.replace_with(str(node)[: match.start(1)].rstrip())


class NovelibCrawler(FictioneerTemplate):
    base_url = ["https://novelib.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".code-block", ".wordads-tag", ".jp-relatedposts"])

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        summary = soup.select_one(self.novel_synopsis_selector)
        if summary:
            self._trim_synopsis(summary)
        super().parse_summary(soup, novel)

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_status(soup, novel)
        for el in soup.select(".story-status-meta"):
            key = el.get_text(" ", strip=True).lower()
            if key in _STATUS:
                novel.status = _STATUS[key]
                return

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_tags(soup, novel)
        novel.tags = [t for t in novel.tags if t.lower() not in _RATING_TAGS]

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_genres(soup, novel)
        novel.genres = [g for g in novel.genres if g.lower() not in _RATING_TAGS]

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        authors = [
            a.get_text(" ", strip=True) for a in soup.select(".story-author-meta a.author-name")
        ]
        if authors:
            novel.author = ", ".join(dict.fromkeys(x for x in authors if x))
        pills = soup.select(".story-genres a.tag-pill, .tag-group a.tag-pill")
        if any("_taxonomy-slug-adult" in str(a.get("class") or "").split() for a in pills):
            novel.is_adult = True

    @staticmethod
    def _trim_synopsis(summary: PageSoup) -> None:
        """Keep the blurb: drop the site blocks that follow it in the summary."""
        # the keyword block (.custom-story-tags) repeats tags already taken from the pills
        for junk in summary.select(
            ".code-block, .wordads-tag, .jp-relatedposts, .custom-story-tags, "
            ".tag-group, script, style"
        ):
            junk.decompose()
        children = summary.find_all(True, recursive=False)
        for i, child in enumerate(children):
            if _SYNOPSIS_END.search(child.get_text(" ", strip=True)):
                for rest in children[i:]:
                    rest.decompose()
                break
        # an unlabeled keyword line can still trail the blurb
        tail = summary.find_all(True, recursive=False)
        while tail and _is_keyword_line(tail[-1].get_text(" ", strip=True)):
            tail.pop().decompose()
        _strip_trailing_keywords(summary)
