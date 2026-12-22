"""cntranslations.com (CN Translations): English BL/GL web novels, Blogger.

One label per novel. A label whose posts are all announcements ("New Series")
is not a novel and is dropped from the catalog.
Novel pages (/p/<slug>.html) carry Title / Author / Genre / Translation Status
and a summary. Chapter posts end with an aggregator line ("posted on
cntranslations [dot] com") and a Previous | Next | ToC bar.
"""

from __future__ import annotations

import re
from typing import Any

from lncrawl.core.models import Novel, NovelStatus
from lncrawl.templates.blogger import BloggerLabelTemplate

_UI = {
    "arrow_drop_down",
    "arrow_drop_up",
    "show more",
    "show less",
    "Summary",
    "Chapter",
    "Latest Releases",
}
_STATUS = {"completed": NovelStatus.completed.value, "ongoing": NovelStatus.ongoing.value}
# The site's default image: the same black cover_00.png is served on all 12 novel pages.
_PLACEHOLDER_COVER = "/s1600/cover_00.png"


class CNTranslationsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://www.cntranslations.com/"]
    language = "en"
    #: announcement posts; a label left with none of these is not a novel
    skip_title_re = re.compile(
        r"^\s*(announcement|notice|index|table of contents|new series)\b", re.IGNORECASE
    )
    body_selector = "div.post-body"

    def list_labels(self) -> list[Any]:
        labels = super().list_labels()
        return [
            label
            for label in labels
            if any(
                not self.skip_title_re.search(e.get("title", {}).get("$t", ""))
                for e in self.label_posts(label)
            )
        ]

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update({"#snippet", ".chapter-nav"})
        self.cleaner.bad_text_regex.add(r"posted on cntranslations")

    def _page_slug(self, label: str) -> str | None:
        """The static page whose title is the novel's title (the posts do not link pages)."""
        want = re.sub(r"[^a-z0-9]+", "", self.label_title(label).lower())
        for slug, title in self.pages().items():
            if re.sub(r"[^a-z0-9]+", "", title.lower()) == want:
                return slug
        return None

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        slug = self._page_slug(label)
        if not slug:
            return
        soup = self.raw_soup(f"{self.home_url}p/{slug}")
        lines = [x.strip() for x in soup.get_text("\n", strip=True).split("\n")]

        def field(name: str) -> str:
            i = lines.index(name) if name in lines else -1
            return lines[i + 1] if 0 <= i < len(lines) - 1 else ""

        title = field("Title:")
        if title:
            novel.alternative_titles = [re.sub(r"^\[.*?\]\s*", "", title)]
        author = re.sub(r"^\[.*?\]\s*", "", field("Author:"))
        if author:
            novel.author = author
        if "Genre:" in lines:
            i = lines.index("Genre:")
            tags = " ".join(lines[i + 1 : i + 3]).split(",")
            novel.tags = [t.strip() for t in tags if t.strip()]
        novel.status = _STATUS.get(field("Translation Status:").lower(), NovelStatus.unknown.value)

        img = soup.select_one("img.ni-img")
        if img and img.get("src") and not str(img["src"]).endswith(_PLACEHOLDER_COVER):
            novel.cover_url = self.image_url(img)

        if "Summary" in lines and "Latest Releases" in lines:
            a, b = lines.index("Summary"), lines.index("Latest Releases")
            blurb = [
                x
                for x in lines[a + 1 : b]
                if x not in _UI and not x.startswith(("CP:", "Tags:", "Translator Note:"))
            ]
            novel.synopsis = "\n".join(blurb)
