"""kitchennovel.com (Kitchen Novel) - English translations, self-hosted WordPress.

One WordPress category per novel; chapters are its posts. Sub-categories (fan
series, side columns) are not novels. Original works, recipes, announcements
and site-navigation categories are site-level non-novel words and are not
listed. Chapters behind the membership block ("You must be a member to access
this content") or carry the lock emoji in the title are skipped and counted as locked.

The translator and editor credit lines ("Translated by X", "Edited by Y") are
removed from the body and recorded as the novel's translators and editors.
"""

from html import unescape
import re
from typing import Any, Dict, List

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.templates.wpcategory import WpCategoryTemplate

#: a category that is not a novel: fan works, originals, recipes, notices, opinion
_NON_NOVEL_RE = re.compile(
    r"fanfic|recipe|announce|uncategorized|opinion|^(?:novel|translations|original(?: works?)?)$",
    re.IGNORECASE,
)
#: "Translated by X", "Edited by Y", "Proofread by Z" at the start of a paragraph
_CREDIT_RE = re.compile(
    r"^\s*(translated|translation|edited|editing|proofread|proofreading)\s+by\s*:?\s*(.+?)\s*$",
    re.IGNORECASE,
)
#: "Author: X" in a chapter header; the value ends at the next field label
_AUTHOR_RE = re.compile(
    r"(?<!post )\bAuthor:\s*(.+?)(?=\s+(?:Translated|Edited|Proofread|Raws?|Link|Approximately|Chapter|Volume|Summary|Synopsis)\b|$)",
    re.IGNORECASE,
)
#: site promo: the site's own name or move notice, support links, review requests
#: (the cleaner matches these case-sensitively, so each letter is written as a class)
_PROMO_PATTERNS = [
    r"[Kk]itchennovel\s*(?:dot|\.)\s*com",
    r"[Kk]o-?[Ff]i\b",
    r"[Pp]atreon",
    r"[Nn]ovel[Uu]pdates",
    r"come over to [Dd]iscord|discord\.gg",
    r"^\s*<?\s*[Pp]revious\s*>?\s*<?\s*[Ii]ndex\s*>?\s*<?\s*[Nn]ext\s*>?\s*$",
]
#: previous/index/next navigation between chapters, as a link or a plain line
_NAV_LINK_RE = re.compile(r"^\s*<?\s*(?:previous|index|next|toc)\s*>?\s*$", re.IGNORECASE)
#: element tags that can hold a credit line
_TEXT_TAGS = [
    "p",
    "div",
    "span",
    "h1",
    "h2",
    "h3",
    "h4",
    "strong",
    "em",
    "b",
    "i",
    "font",
]


class KitchenNovelCrawler(WpCategoryTemplate):
    base_url = ["https://kitchennovel.com/"]
    language = "en"
    has_mtl = False
    #: the lock emoji in a post title marks a membership post (skipped at list time)
    locked_title_re = re.compile(r"\U0001F512")
    #: the membership wall in a body: its plugin class, or its text (the wording varies per novel)
    locked_body_re = re.compile(
        r"pmpro_content_message|You must be a (?:[\w ]+ )?member to access this content",
        re.IGNORECASE,
    )

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        for pattern in _PROMO_PATTERNS:
            self.cleaner.bad_text_regex.add(pattern)
        self.translators: List[str] = []
        self.editors: List[str] = []

    def _categories(self, query: str, pages: int) -> List[Dict[str, Any]]:
        cats = super()._categories(query, pages)

        def is_non_novel(c: Dict[str, Any]) -> bool:
            return any(
                _NON_NOVEL_RE.search(unescape(str(c.get(k) or ""))) for k in ("slug", "name")
            )

        # a novel is a top-level category; sub-categories are side collections
        # (fan works, the translator's opinion column) and are not listed
        return [c for c in cats if not c.get("parent") and not is_non_novel(c)]

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        """Author from the chapter headers on the novel's category page."""
        text = self.scraper.get_soup(cat["link"]).get_text(" ", strip=True)
        m = _AUTHOR_RE.search(text)
        if m and len(m.group(1)) <= 120:
            novel.author = m.group(1).strip(" :|")

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        for a in soup.find_all("a"):
            if _NAV_LINK_RE.match(a.get_text(" ", strip=True)):
                a.decompose()
        for el in soup.find_all(_TEXT_TAGS):
            if el.find(["p", "div"]):
                continue
            m = _CREDIT_RE.match(el.get_text(" ", strip=True))
            if not m:
                continue
            role, names = (m.group(1) or "").lower(), m.group(2) or ""
            target = self.editors if role.startswith(("edit", "proof")) else self.translators
            for name in re.split(
                r"\s*(?:&|,| and )\s*", re.split(r"\s+from\s+", names)[0].strip(" .")
            ):
                name = name.strip()
                if name and len(name) <= 80 and name not in target:
                    target.append(name)
            el.extract()
        super().parse_chapter_body(soup, chapter)
