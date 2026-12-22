"""sousetsuka.com — English web novel translations, Blogger (www host).

One label = one novel; posts carry "Web Novel" plus the novel's label. The
novel page (``/p/<slug>.html``, found through the label's posts) carries the
``Author:`` line, the synopsis, the original-work link and the chapter links.
Chapter bodies end with "Previous Chapter / Next Chapter" text links, which
are dropped. A novel page not named by its label's words is found through the
home menu link whose text names the label or appears in its post titles.
The apex host fails TLS, so the www host is used.
"""

from __future__ import annotations

import logging
import re
from typing import cast

from lncrawl.core.models import Chapter, Novel
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate, _clean

logger = logging.getLogger(__name__)

#: site-level words that are never a novel label
_NON_NOVEL = re.compile(
    r"^(?:off ?topic|announcements?|news|raws?|support|projects?)$", re.IGNORECASE
)
#: site watermark line ("...latest updates at Sousetsuka .com", "...any other site...")
_WATERMARK = r"(?i:(?:catch the latest updates and edits at|reading this novel at any other site than)\s+sousetsuka)"
#: navigation text at the end of a chapter body
_NAV = re.compile(r"^(?:(?:previous|next) chapter\s*)+$", re.IGNORECASE)


_FIELD_AUTHOR = re.compile(r"^author\s*:\s*(.*)$", re.IGNORECASE)
_FIELD_SYN = re.compile(r"^synopsis\s*:\s*(.*)$", re.IGNORECASE)
#: the page's credit lines that end the synopsis
_FIELD_STOP = re.compile(r"^(?:original|translator|illustrator|artist)\b", re.IGNORECASE)


class SousetsukaCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://www.sousetsuka.com/"]
    language = "en"
    excluded_label_re = _NON_NOVEL
    menu_page_re = re.compile(r"(?:https?://(?:www\.)?sousetsuka\.com)?/p/([^/?#]+\.html)")

    def initialize(self) -> None:
        super().initialize()
        # Site watermark lines inside translator notes (credit, not a note).
        self.cleaner.bad_text_regex.add(_WATERMARK)

    # -- novel --------------------------------------------------------- #

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        slug = self.label_page_slug(label)
        if not slug:
            logger.warning("No novel page for label %s; metadata unavailable", label)
            return
        soup = self.raw_soup(f"{self.home_url}p/{slug}")
        body = soup.select_one("div.post-body")
        if body is None:
            return
        # Text lines, whatever the block (<p>, <div>, <b>, <br>): the page mixes them.
        paras = [_clean(x) for x in body.get_text("\n").split("\n")]
        paras = [p for p in paras if p]

        # "Author:" / "Author :" line; the name is inline or on the next line.
        author_at = next((i for i, p in enumerate(paras) if _FIELD_AUTHOR.match(p)), None)
        if author_at is not None:
            inline = _clean(cast("re.Match[str]", _FIELD_AUTHOR.match(paras[author_at])).group(1))
            novel.author = inline or (paras[author_at + 1] if author_at + 1 < len(paras) else "")
            start = author_at + (1 if inline else 2)
            # Synopsis: after its "Synopsis:" header when the page has one.
            syn_at = next(
                (i for i in range(start, len(paras)) if _FIELD_SYN.match(paras[i])),
                None,
            )
            rest, body_from = [], start
            if syn_at is not None:
                inline_syn = _clean(cast("re.Match[str]", _FIELD_SYN.match(paras[syn_at])).group(1))
                rest = [inline_syn] if inline_syn else []
                body_from = syn_at + 1
            stop = next(
                (i for i in range(body_from, len(paras)) if _FIELD_STOP.match(paras[i])),
                len(paras),
            )
            novel.synopsis = "\n".join(rest + paras[body_from:stop])

        img = body.find("img")
        if img is not None:
            novel.cover_url = self.image_url(img)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        for el in body.find_all(["a", "div", "p", "span", "b", "i"]):
            if _NAV.match(_clean(el.get_text(" ", strip=True))) and el.find("img") is None:
                el.decompose()
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
        return
