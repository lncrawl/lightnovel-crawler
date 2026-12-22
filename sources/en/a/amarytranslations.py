"""amarytranslations.blogspot.com (Amary Translations): English web novels, Blogger.

One label = one novel ("Title - Chapter N"). The catalog is the label list
minus the non-novel "CustomFooter" label. Chapter bodies checked so far are
full text. The Patreon / Ko-fi buttons sit on the homepage and novel pages,
not on the chapter bodies, so only the template's locked_re applies.
Cover, genres, status and synopsis come from the novel's static index page.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from bs4 import BeautifulSoup

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.templates.blogger import BloggerLabelTemplate
from lncrawl.utils.source_tools import drop_matching

logger = logging.getLogger(__name__)
_MAX_SYNOPSIS_LINES = 40
# Heading the bodies open with, repeating the chapter title: "Chapter 31: Name".
_HEADING_RE = re.compile(r"^Chapter \d+: ")
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}
# Static page feed, cached per host: [(page url, normalised page title)]
_PAGES: dict[str, list[tuple[str, str]]] = {}
# A page title is cut at its first separator: "Isekai Domination Can Wait. First, I Need..."
# names the novel "Isekai Domination Can Wait".
_TITLE_HEAD_RE = re.compile(r"\s*[.:~|]\s*")


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _page_tail(link: str) -> str:
    """The page slug of a /p/ link, without its .html suffix."""
    return re.sub(r"\.html?$", "", link.rsplit("/p/", 1)[-1], flags=re.IGNORECASE)


def _index_link(crawler: Any, label: str) -> str | None:
    """Novel index page of a label: the page with that exact slug, else the page whose
    title, cut at its first separator, is the label.

    No substring match: label "Dragon" must not pick "The Dragon Keeper's Wife" or
    "Dragon Academy Tale". Without a match the metadata is left empty.
    """
    if crawler.home_url not in _PAGES:
        data = crawler.scraper.get_json(
            f"{crawler.home_url}feeds/pages/default?alt=json&max-results=500"
        )
        pages: list[Any] = []
        for e in data.get("feed", {}).get("entry") or []:
            link = next(
                (x["href"] for x in e.get("link", []) if x.get("rel") == "alternate"),
                "",
            )
            if "/p/" in link:
                pages.append((link, e.get("title", {}).get("$t", "")))
        _PAGES[crawler.home_url] = pages
    want = _slug(label)
    pages = _PAGES[crawler.home_url]
    for link, _ in pages:
        if _slug(_page_tail(link)) == want:
            return link
    for link, title in pages:
        if title and _key(_TITLE_HEAD_RE.split(title.strip(), maxsplit=1)[0]) == _key(label):
            return link
    logger.warning("No index page with slug or title matching %r; novel metadata left empty", label)
    return None


# A support line names Patreon / Ko-fi with a call to action aimed at the reader, or is only a name or
# a link to them. A line with a third-person pronoun is a sentence about the story, never a footer.
_SUPPORT_RE = re.compile(
    r"^(?!.*\b(?:he|she|her|hers|his|him|they|them|their)\b)"
    r"(?=.*\b(?:patreon|ko-fi)\b)"
    r"(?=.*\b(?:support (?:us|me)|supporting us|join (?:us|me|my|our|to|for)|become an?|subscribe|tip me|early access|supporters?)\b)"
    r"|^(?:patreon|ko-fi)$"
    r"|^(?:https?://)?(?:www\.)?(?:patreon\.com|ko-fi\.com)/\S*$",
    re.IGNORECASE,
)


def _lines(soup: BeautifulSoup) -> list[str]:
    post = soup.select_one("div.post-body") or soup
    return [x.strip() for x in post.get_text("\n", strip=True).split("\n") if x.strip()]


def _value(lines: list[str], label: str) -> str:
    """Value of a "Label:" field, whether it sits on the same line or the next one."""
    for i, line in enumerate(lines):
        if line == label and i + 1 < len(lines):
            return lines[i + 1]
        if line.startswith(label + " "):
            return line[len(label) + 1 :].strip()
    return ""


def _drop_heading(body: str) -> str:
    return drop_matching(body, _HEADING_RE, max_length=150)


class AmaryTranslationsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://amarytranslations.blogspot.com/"]
    language = "en"
    excluded_labels = BloggerLabelTemplate.excluded_labels | {"customfooter"}
    body_selector = "div.post-body.entry-content, div.post-body"

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        link = _index_link(self, label)
        if not link:
            return
        soup = self.raw_soup(link)
        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            novel.cover_url = str(og["content"] or "")
        lines = _lines(soup)
        genre = _value(lines, "Genre:")
        if genre:
            novel.tags = [g.strip() for g in genre.split(",") if g.strip()]
        label_text = "Translation Status:"
        status_idx = next((i for i, x in enumerate(lines) if x.startswith(label_text)), None)
        if status_idx is not None:
            # Value on the same line, or on the next one.
            value = lines[status_idx][len(label_text) :].strip()
            body = status_idx + 1
            if not value and body < len(lines):
                value = lines[body]
                body += 1
            novel.status = _STATUS.get(value.lower(), NovelStatus.unknown.value)
            marker = next(
                (i for i, x in enumerate(lines) if i >= body and x.startswith("Loading chapters")),
                None,
            )
            # Stop at the marker, or at the line cap when there is none.
            cap = min(len(lines), body + _MAX_SYNOPSIS_LINES)
            end = marker if marker is not None else cap
            # Cut at the first support line (Patreon/Ko-fi plus a call to action), marker or not.
            support = next((i for i in range(body, end) if _SUPPORT_RE.search(lines[i])), None)
            if support is not None:
                end = support
            if marker is None:
                logger.warning(
                    "No 'Loading chapters' marker on %s; synopsis cut at line %d (support line or %d-line cap)",
                    link,
                    end - body,
                    _MAX_SYNOPSIS_LINES,
                )
            novel.synopsis = "\n".join(lines[body:end])

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        # Chapter titles are "<novel title> - Chapter N"; the novel title is the full title, which can
        # differ from the label. Keep the part from "Chapter" on.
        for ch in novel.chapters:
            ch.title = re.sub(r"^.*\s-\s+(?=Chapter\b)", "", ch.title)

    def download_chapter(self, chapter: Chapter) -> None:
        super().download_chapter(chapter)
        chapter.body = _drop_heading(chapter.body or "")
