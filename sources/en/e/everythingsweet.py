"""everythingsweet.me (Everything Sweet): drama blog with Blogger novel series.

Novels are the series labels on the posts filed under the blog's novel category
labels ("Translations", "DramaQueen novels"). Labels that name the same posts (one
series under a Chinese title, an English title and an author name) are merged into
one novel, read through its most-used label. Fan fiction, drama and genre labels
are excluded by ``excluded_label_re``. The novel title comes from the post titles,
since the blog has no per-series page. Image-source credit lines at the chapter
tail are dropped.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from lncrawl.core.models import Chapter
from lncrawl.templates.blogger import BloggerLabelTemplate
from lncrawl.utils.source_tools import drop_matching

# Image-source credits closing a chapter ("Image taken from:", "Pic credit:", a bare art-site URL).
_CREDIT_RE = re.compile(
    r"^(?:image(?:\s+(?:source|taken from))?|pic(?:ture)?\s+credit|photo\s+credit|credit)\s*:"
    r"|^https?://\S*(?:deviantart|photobucket|pinterest|tumblr)\.\S+$",
    re.IGNORECASE,
)


class EverythingSweetCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["http://www.everythingsweet.me/"]
    language = "en"
    novel_category_labels = ("Translations", "DramaQueen novels")
    excluded_label_re = re.compile(
        r"^(?:chinese novels|translations|dramaqueen.*|fan ?fiction|it.?s okay.*|its okay.*"
        r"|古代.*|ancient|仙侠.*|xian xia)$",
        re.IGNORECASE,
    )

    def list_labels(self) -> list[str]:
        # label -> ids of the category posts that carry it
        by_label: dict[str, set[str]] = {}
        for cat in self.novel_category_labels:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default/-/{quote(cat, safe='')}?alt=json&max-results=150"
            )
            for e in (data.get("feed", {}) or {}).get("entry") or []:
                post_id = e.get("id", {}).get("$t", "")
                for c in e.get("category", []):
                    term = c.get("term", "").strip()
                    if term and not (
                        self.excluded_label_re and self.excluded_label_re.search(term)
                    ):
                        by_label.setdefault(term, set()).add(post_id)
        # Merge labels that share posts into one group (one novel).
        groups: list[tuple[Any, ...]] = [({t}, set(ids)) for t, ids in by_label.items()]
        merged_any = True
        while merged_any:
            merged_any = False
            for i in range(len(groups)):
                for j in range(i + 1, len(groups)):
                    if groups[i][1] & groups[j][1]:
                        groups[i] = (
                            groups[i][0] | groups[j][0],
                            groups[i][1] | groups[j][1],
                        )
                        del groups[j]
                        merged_any = True
                        break
                if merged_any:
                    break
        novels: list[Any] = []
        for labels, ids in groups:
            if len(ids) < 2:
                continue
            # The most-used label reads the most posts of the group.
            novels.append(max(labels, key=lambda t: (len(by_label[t]), t)))
        return sorted(novels, key=str.lower)

    def download_chapter(self, chapter: Chapter) -> None:
        super().download_chapter(chapter)
        chapter.body = drop_matching(chapter.body or "", _CREDIT_RE)

    def label_title(self, label: str) -> str:
        # A post-title initials code ("FOF") takes the full title of the label it spells.
        title = super().label_title(label)
        if not re.fullmatch(r"[A-Z]{2,6}", title):
            return title
        for full in self.list_labels():
            words = [w for w in re.findall(r"[A-Za-z][A-Za-z']*", full) if w.lower() != "the"]
            if "".join(w[0] for w in words).upper() == title:
                return full
        return title
