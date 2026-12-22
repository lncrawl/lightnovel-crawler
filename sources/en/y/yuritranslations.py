"""yuritranslations.wordpress.com: WordPress.com blog of a fan translation group.

Route: WordPress.com public API (wordpress_com). Each novel is a category; the Announcements
category is not a novel. A novel's info post (titled with the novel's name, or whose URL slug
is the category slug) gives the author, synopsis and cover; it is not a chapter. The credit
line of each chapter names the translating group.
"""

from __future__ import annotations

from html import unescape
import re
from typing import Any
from urllib.parse import unquote, urlparse

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)
from lncrawl.utils.source_tools import drop_matching

# Support, site-credit and navigation paragraphs of the translation template.
_PROMO = (
    r"(?i:ko-?fi|previous\s*/\s*toc|previous chapter|next chapter|follow @yuri"
    r"|fan translation presented by|support the (?:site|author|translator)"
    r"|support the original translation|support us! read it on our site"
    r"|rea\s*d\s+on\s+yu\s*ri\s*tran\s*s?\s*lations|yu\s*ri\s*trans\s*lations"
    r"|donate to the site|you can also donate to the translator)"
)
# Credit line of each chapter's template: the group that presents the translation.
_CREDIT = re.compile(r"fan translation presented by\s+([^.<]+?)\s*\.", re.IGNORECASE)
# Credit lines of a chapter: "Co-translator: X", "Editor : X" (a label at the start of a paragraph).
_CREDIT_LABEL = (
    r"^\s*(?i:co-?translators?|editors?|editor\(s\)|proofreaders?|cleaners?|typesetters?)\s*[:：]"
)
# Labels of an info post: "Label: value", or a label line followed by its value lines.
_INFO_LABELS = {
    "author",
    "authors",
    "synopsis",
    "summary",
    "description",
    "status",
    "table of contents",
    "table of content",
    "total chapters",
    "raw link",
}
_STATUS = {"ongoing": NovelStatus.ongoing, "completed": NovelStatus.completed}
_TOC_LABELS = {"table of contents", "table of content"}
_BLOCKS = ["p", "li", "div", "h1", "h2", "h3", "h4", "h5", "h6"]


def _info_fields(root: Any) -> dict[str, str]:
    """Label values of an info post. A label's value is the text after "Label:" or the
    following lines up to the next label; the synopsis ends at a separator line or at the
    table of contents. Without a synopsis label, the text after the author is the synopsis."""
    parsed: list[Any] = []
    for el in root.find_all(_BLOCKS):
        if el.find(_BLOCKS):  # a container: its leaf blocks are read instead
            continue
        text = el.get_text(" ", strip=True)
        if not text:
            continue
        head, sep, rest = text.partition(":")
        if sep and head.strip().lower() in _INFO_LABELS:
            parsed.append((head.strip().lower(), rest.strip()))
        elif text.strip().rstrip(":").strip().lower() in _INFO_LABELS:
            parsed.append((text.strip().rstrip(":").strip().lower(), ""))
        else:
            parsed.append((None, text))

    after_author = None if any(key == "synopsis" for key, _ in parsed) else "synopsis"
    fields: dict[str, list[Any]] = {}
    current = None
    for key, value in parsed:
        if key is not None:
            if key in _TOC_LABELS:
                current = None
                continue
            current = key
            if value:
                fields.setdefault(key, []).append(value)
                if key == "author":
                    current = after_author
            continue
        if not re.search(r"\w", value):  # separator line
            current = None
            continue
        if current is None:
            continue
        fields.setdefault(current, []).append(value)
        if current == "author":  # the author is a single line
            current = after_author
    return {k: (", " if k in ("author", "authors") else "\n").join(v) for k, v in fields.items()}


def _slug_of_url(url: str) -> str:
    return slugify(unquote(urlparse(url or "").path.rstrip("/").rsplit("/", 1)[-1]))


def _is_info_post(post: dict[str, Any], name: str, cat_slug: str, root_of: Any) -> bool:
    """Info post: its title is the novel's name, or its URL slug is the category slug, or
    its text is a metadata block with Author and Synopsis labels. The last two rules catch
    titles that differ from the category name ("How Luck…", "…Protagonist Again")."""
    if slugify(unescape(post.get("title") or "")) == slugify(name):
        return True
    if bool(cat_slug) and _slug_of_url(str(post.get("URL") or "")) == slugify(unquote(cat_slug)):
        return True
    if not post.get("content"):
        return False
    fields = _info_fields(root_of(post["content"]))
    return "author" in fields and "synopsis" in fields


class YuriTranslationsCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://yuritranslations.wordpress.com/"]
    language = "en"
    category_fallback = True
    non_novel_re = re.compile(r"^(announcements?|no-category|uncategorized)$")
    locked_re = re.compile(
        r"(?:contact|message) me (?:on|via) ko-?fi|to get the password", re.IGNORECASE
    )

    def initialize(self) -> None:
        super().initialize()
        self._info_post: dict[str, Any] | None = None

    def _download_chapter_body(self, chapter: Chapter) -> str:
        body = super()._download_chapter_body(chapter)
        body = drop_matching(body, _PROMO)
        return drop_matching(body, _CREDIT_LABEL)

    def novel_key(self, post: dict[str, Any]) -> str | None:
        for cat in (post.get("categories") or {}).values():
            name = unescape(cat.get("name") or "").strip()
            cat_slug = cat.get("slug", "")
            if not name or self.non_novel_re.match(cat_slug):
                continue
            if self._is_info_post(post, name, cat_slug):
                # Keep the info post of the novel being read; it is not a chapter.
                if getattr(self, "_info_post", None) is None and _slug_of_url(
                    self.novel_url
                ) == slugify(unquote(cat_slug)):
                    self._info_post = post
                return None
            return name
        return None

    def _is_info_post(self, post: dict[str, Any], name: str, cat_slug: str) -> bool:
        return _is_info_post(post, name, cat_slug, self.make_soup)

    def _page_for(self, cat: dict[str, Any], pages: Any) -> str:
        # The novel's category page: menu links can point at a dated info post instead.
        return f"{self.home_url}category/{cat['slug']}/"

    def _read_novel(self, novel: Novel) -> None:
        self._info_post = None
        super()._read_novel(novel)
        # The group named in the credit line is the translator; no person is named.
        for body in list(getattr(self, "_bodies", {}).values())[:3]:
            m = _CREDIT.search(self.make_soup(body).get_text(" ", strip=True))
            if m:
                self.translators = [m.group(1).strip()]
                break
        # novel_key() may have stored the novel's info post during the walk above.
        info_post: dict[str, Any] | None = getattr(self, "_info_post", None)
        if info_post and info_post.get("content"):
            root = self.make_soup(info_post["content"])
            fields = _info_fields(root)
            self.novel_author = fields.get("author", "")
            self.novel_synopsis = fields.get("synopsis", "")
            if "status" in fields:
                self.status = _STATUS.get(fields["status"].strip().lower(), NovelStatus.unknown)
            img = root.find("img")
            if img:
                self.novel_cover = str(img.get("data-orig-file") or self.image_url(img) or "")
        # Chapter titles without the novel name in front ("Name Chapter 3" -> "Chapter 3").
        prefix = re.compile(rf"^\s*{re.escape(self.novel_title)}\s*[-–:|]?\s*", re.IGNORECASE)
        for c in self.chapters:
            c.title = prefix.sub("", c.title or "").strip() or c.title
