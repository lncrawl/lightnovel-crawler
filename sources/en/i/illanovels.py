"""illanovels.com (Illa Novels) - English translations of Chinese web novels.

Blogger on a custom domain. One label per novel; the label's novel page
(static ``/p/<slug>.html``) is what makes a label a novel, so labels without
one are not listed. Author, synopsis and cover come from that novel page.
Share bar and donation lines are site boilerplate and are removed from bodies.
Chapters are free text with no lock on the site.
"""

from __future__ import annotations

import re
from typing import Any

from bs4 import Tag

from lncrawl.core.models import Novel
from lncrawl.templates.blogger import BloggerLabelTemplate

#: the site's share bar and support line, repeated under every chapter
_BOILERPLATE = [
    r"^\s*Email This\s*BlogThis!.*Share to.*$",
    r"^\s*-*\s*Support our hard work!.*$",
]
#: "by <Author>" in the novel page's first line, before the synopsis heading
_AUTHOR_RE = re.compile(r"\bby\s+(.{1,80}?)\s+(?:Summary|Synopsis)\b", re.IGNORECASE)
_SYNOPSIS_HEAD_RE = re.compile(r"^\s*(?:summary|synopsis|sypnosis)\s*$", re.IGNORECASE)
#: the synopsis ends at the table of contents or a chapter list
_SYNOPSIS_END_RE = re.compile(r"^\s*(?:tables? of contents?|contents?|chapters?)\b", re.IGNORECASE)
#: ad slots and scripts sitting between the synopsis paragraphs (never text)
_JUNK_TAGS = ("script", "style", "noscript", "ins")
_JUNK = "script, style, noscript, ins, .adsbygoogle"


class IllaNovelsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://www.illanovels.com/"]
    language = "en"
    has_mtl = False
    require_novel_page = True

    def initialize(self) -> None:
        super().initialize()
        for pattern in _BOILERPLATE:
            self.cleaner.bad_text_regex.add(pattern)

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        slug = self.novel_page_slug(label)
        if not slug:
            return
        body = self.raw_soup(f"{self.home_url}p/{slug}").select_one("div.post-body")
        if body is None:
            return
        m = _AUTHOR_RE.search(body.get_text(" ", strip=True))
        if m and len(m.group(1)) <= 120:
            novel.author = m.group(1).strip(" :|")
        synopsis = self._synopsis(body)
        if synopsis:
            novel.synopsis = synopsis
        img = body.select_one("img")
        if img:
            novel.cover_url = self.image_url(img)

    @staticmethod
    def _synopsis(body: Tag) -> str:
        """Text after the "Summary" heading, up to the table of contents or the next heading."""
        head: Tag | None = next(
            (
                h
                for h in body.find_all(["h1", "h2", "h3"])
                if _SYNOPSIS_HEAD_RE.match(h.get_text(" ", strip=True))
            ),
            None,
        )
        if head is None:
            return ""
        lines: list[Any] = []
        for sib in head.find_next_siblings():
            if sib.name in _JUNK_TAGS or "adsbygoogle" in (sib.get("class") or []):
                continue
            for junk in sib.select(_JUNK):
                junk.decompose()
            text = sib.get_text(" ", strip=True)
            if _SYNOPSIS_END_RE.match(text):
                break
            if text:
                lines.append(text)
        return "\n".join(lines)
