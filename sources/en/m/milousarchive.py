"""milousarchive.com (Milou Archive) - English translations of Chinese web novels.

WordPress, read through the public REST API only (``WpCategoryTemplate``): the
HTML is behind a proof-of-work wall, the REST API is open. Each novel is a post
category; its chapters are the posts in that category, oldest first.

The category description is a plain-text metadata block, one ``Key: value`` per
line, for example::

    Tag: MATFS
    Raw Title: 四时赶山记
    English Title: ...
    Author: Gu Gu Fu Si, 菇菇弗斯
    No. Of Chapters: Completed (113 Main + 17 Extras)
    Raw Link: https://www.jjwxc.net/onebook.php?novelid=9230418

Used here: the English title (the category name is the same), the raw title as
an alternative title, the author, and the status (``Completed`` / ``Ongoing``
at the start of "No. Of Chapters"). The description has no synopsis, so the
template's copy of it is cleared. No cover, genres, or translator credit is
published in the REST data, so those stay empty.

Not on the site: adult flag and tags. Locked posts, if any, are skipped by the
template (no lock marker was seen in the sampled chapters).
"""

import logging
import re
from typing import Any, Dict

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.core.models import NovelStatus
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_ABBR_RE = re.compile(r"^[A-Za-z0-9]{2,8}[\s\-]+(?=Chapter\b)", re.IGNORECASE)
_DONATE_RE = re.compile(r"ko-?fi|patreon", re.IGNORECASE)
_FIELD_RE = re.compile(r"^\s*([A-Za-z .]+?)\s*:\s*(.*?)\s*$")
_STATUS_RE = re.compile(r"^\s*(completed|ongoing|hiatus)\b", re.IGNORECASE)


def _fields(description: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for line in (description or "").replace("\r", "\n").split("\n"):
        m = _FIELD_RE.match(line)
        if m and m.group(2):
            out.setdefault(m.group(1).strip().lower(), m.group(2).strip())
    return out


class MilouarchiveCrawler(WpCategoryTemplate):
    base_url = ["https://milousarchive.com/"]
    language = "en"

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        # Titles start with the abbreviation: "TSWT Chapter 1".
        for ch in novel.chapters:
            ch.title = _ABBR_RE.sub("", ch.title or "")

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        # Short Ko-fi / Patreon shout-outs added by the aggregator.
        for el in soup.find_all(["p", "div"]):
            t = " ".join(el.text.split())
            if t and len(t) < 250 and _DONATE_RE.search(t):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(soup)

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        # The template copied the description as the synopsis; it is metadata.
        novel.synopsis = ""
        f = _fields(cat.get("description", ""))

        if f.get("author"):
            novel.author = f["author"]
        alt = []
        raw = f.get("raw title")
        if raw:
            alt.append(raw)
        english = f.get("english title")
        if english and english != novel.title:
            alt.append(english)
        if alt:
            novel.alternative_titles = alt

        chapters_line = f.get("no. of chapters", "")
        m = _STATUS_RE.match(chapters_line)
        if m:
            novel.status = {
                "completed": NovelStatus.completed,
                "ongoing": NovelStatus.ongoing,
                "hiatus": NovelStatus.hiatus,
            }[m.group(1).lower()].value
        else:
            novel.status = NovelStatus.unknown.value
