"""liliesareflowers.blogspot.com (Lilies are Flowers) - English translations.

Blogger, one label per novel; the label's static novel page makes it a novel.
Genre, language and meta labels (BL, CN/JP web novel, Mature, Announcement, ...)
are site-level non-novel words and are not listed. A label whose posts are all
announcements holds no chapters and is not listed. Some chapters are behind a
password on an off-site link ("Please ensure that you are of legal age ...
Password: ..."): those are skipped and counted, not read.
"""

from __future__ import annotations

import re
from typing import Any

from lncrawl.core.models import Chapter, Novel
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

#: site boilerplate: the support-me footer and a bare "Next" nav link
_BOILERPLATE = [
    r"^\s*You can support me by sending some love\b.*$",
    r"^[\s|•·-]*(?:[Tt][Oo][Cc]|[Tt]able of [Cc]ontents|[Pp]revious|[Nn]ext)(?:[\s|•·-]+(?:[Tt][Oo][Cc]|[Tt]able of [Cc]ontents|[Pp]revious|[Nn]ext))*[\s|•·-]*$",
]
#: a link whose whole text is a nav word ("Next", "ToC") is removed from the body
_NAV_LINK_RE = re.compile(r"^\s*(?:[Tt][Oo][Cc]|[Tt]able of [Cc]ontents|[Pp]revious|[Nn]ext)\s*$")
#: an announcement post: its title or a category says so ("[Announcement]", "[Annoucement]")
_ANNOUNCE_RE = re.compile(r"^\s*\[?\s*annou", re.IGNORECASE)
#: "Author: X" on a novel page; the value ends at the next field label
_AUTHOR_RE = re.compile(
    r"\bAuthor:\s*(.+?)(?=\s+(?:Chapters?|Synopsis|Contents?|Support|Raws?|Raw title|Title|Translat\w*)\b\s*:?|$)",
    re.IGNORECASE,
)
#: the synopsis: text after "Synopsis:" up to the contents list or the author's note
_SYNOPSIS_RE = re.compile(
    r"\bSynopsis:\s*(.+?)(?=\s*(?:Contents?:|Chapters?:|A/N|———|$))",
    re.IGNORECASE | re.DOTALL,
)
#: the lock emoji in a novel page title (the locked posts' title mark)
_LOCK_MARK_RE = re.compile(r"\s*🔒\s*")


def _is_announcement(entry: dict[str, Any]) -> bool:
    terms = [c.get("term", "") for c in entry.get("category", [])]
    title = entry.get("title", {}).get("$t", "")
    return bool(_ANNOUNCE_RE.search(title)) or any(_ANNOUNCE_RE.search(t) for t in terms)


class LiliesAreFlowersCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://liliesareflowers.blogspot.com/"]
    language = "en"
    has_mtl = False
    require_novel_page = True
    excluded_label_re = re.compile(
        r"^(?:bl|cn web novel|jp web novel|jp light novel|mature|erova|announcements?"
        r"|personal|original story|teasers?|what i read|gush|translated|not translated"
        r"|rant|manga|blogger set-up|ramblings|reading list|commissions)$",
        re.IGNORECASE,
    )
    # The full-content feed is read so password-gated posts are skipped here.
    skip_locked_in_feed = True
    locked_re = re.compile(
        r"Please ensure that you are of legal age before proceeding|To view, key \"",
        re.IGNORECASE,
    )

    def initialize(self) -> None:
        super().initialize()
        for pattern in _BOILERPLATE:
            self.cleaner.bad_text_regex.add(pattern)

    def list_labels(self) -> list[str]:
        return [x for x in super().list_labels() if not self._only_announcements(x)]

    def _only_announcements(self, label: str) -> bool:
        """True when the label's posts (the template's cached first page) are all announcements."""
        entries = self.label_posts(label)
        return bool(entries) and all(_is_announcement(e) for e in entries)

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        slug = self.novel_page_slug(label)
        if not slug:
            return
        body = self.raw_soup(f"{self.home_url}p/{slug}").select_one("div.post-body")
        if body is None:
            return
        text = body.get_text(" ", strip=True)
        m = _AUTHOR_RE.search(text)
        if m and len(m.group(1)) <= 120:
            novel.author = m.group(1).strip(" :|")
        m = _SYNOPSIS_RE.search(text)
        if m:
            novel.synopsis = m.group(1).strip()
        img = body.select_one("img")
        if img:
            novel.cover_url = self.image_url(img)

    def label_title(self, label: str) -> str:
        return _LOCK_MARK_RE.sub(" ", super().label_title(label)).strip()

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (password): {chapter.url}")
        for a in body.find_all("a"):
            if _NAV_LINK_RE.match(a.get_text(" ", strip=True)):
                a.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return
