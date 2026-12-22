"""fanxiaorong.wordpress.com (Xiao Rong Translations): fan translations of Chinese web novels.

Route: WordPress.com public API (wordpress_com). Each novel is a child category of "Translations".
The category's posts are release announcements; each one links the chapter page where the text
is (``<novel>/chapter-N/``), and that page's ``div.post-content`` is the chapter body. Posts
without such a link (schedules, notices) are not chapters and are dropped. The novel's menu page,
when the home menu links it, gives the author and summary. A password-protected chapter is
raised as locked and skipped.
"""

from __future__ import annotations

from html import unescape
import re
from typing import Any
from urllib.parse import urlparse

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

# "Translations" is the parent of the novel categories; "uncategorized" is WordPress's default bucket.
_NON_NOVEL = re.compile(r"^(translations|uncategorized|no-category)$")
# The chapter page an announcement links to: ``/<novel>/chapter-N/`` (not a comment page).
_CHAPTER_HREF = re.compile(r"/chapter-[\w-]+/?$")
# Navigation bar of a chapter page: a paragraph holding only these words and links.
_NAV_LABELS = {"Previous", "Table Of Contents", "Next"}
_NAV_WORDS = {"Previous", "Table", "Of", "Contents", "Next"}


def _key(text: str) -> str:
    """A name compared without case, spaces (incl. non-breaking) and apostrophes."""
    return re.sub(r"[\s '’]+", "", text).lower()


# A "(Dropped)" marker on a novel's name: the translation was abandoned. The model has no dropped
# status; "cancelled" is the status the other sources use for it (tsundoku).
_DROPPED_RE = re.compile(r"\s*\(\s*dropped\s*\)", re.IGNORECASE)
_AUTHOR = re.compile(r"Author:\s*(.+?)\s*Summary:", re.DOTALL)
_SUMMARY = re.compile(
    r"Summary:\s*(.+?)(?=\s*(?:Table of Contents|Contents:|Chapter\s*\d|$))",
    re.DOTALL | re.IGNORECASE,
)
# A bracketed, comma-separated list closing the summary: the novel's genre tags.
_TAGS_END = re.compile(r"\[([^\[\]]*,[^\[\]]*)\]\s*$")


class FanXiaoRongCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://fanxiaorong.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL

    def novel_key(self, post: dict[str, Any]) -> str | None:
        for c in (post.get("categories") or {}).values():
            if not self.non_novel_re.match(c.get("slug", "")):
                return unescape(c["name"]).strip()
        return None

    def _page_for(self, cat: dict[str, Any], pages: Any) -> str:
        """Every novel category is read by its category URL (the posts), not by its menu page."""
        return f"{self.home_url}category/{cat['slug']}/"

    def _chapter_link(self, html: str) -> str | None:
        """The chapter page an announcement post links to, or None for a non-chapter post."""
        if not html:
            return None
        host = urlparse(self.home_url).netloc
        for a in self.make_soup(html).select("a[href]"):
            href = str(a["href"]).split("#")[0]
            if urlparse(href).netloc == host and _CHAPTER_HREF.search(href):
                return href
        return None

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        if _DROPPED_RE.search(self.novel_title):
            self.status = NovelStatus.cancelled
            self.novel_title = _DROPPED_RE.sub("", self.novel_title).strip()
        chapters = [c for c in self.chapters if self._chapter_link(self._bodies.get(c.url, ""))]
        if not chapters:
            raise LNException(f"No chapter links in the posts of {self.novel_url}")
        # Titles read "<Novel>: Chapter N"; keep the part after the novel's own name.
        key = _key(self.novel_title)
        for i, c in enumerate(chapters, 1):
            c.id = i
            head, sep, rest = (c.title or "").partition(":")
            if sep and _key(head) in (key, "the" + key):
                c.title = rest.strip()
        self.chapters = chapters
        self.novel_author = ""
        self.novel_synopsis = ""
        # Apostrophes are dropped ("Secretary's" and "Secretary’s" both become "secretarys").
        slug = slugify(self.novel_title.replace("'", "").replace("’", ""))
        pages = self._menu_pages()
        # A menu label can carry a suffix ("... (Dropped)"): the menu entry for a novel is its exact
        # title slug, else the first label that starts with it.
        page = pages.get(slug) or next(
            (u for k, u in pages.items() if k.startswith(slug + "-")), None
        )
        if not page:
            return
        soup = self.get_soup(page)
        # The series page's heading carries the marker when the menu label does.
        heading = soup.select_one("h1")
        if heading and _DROPPED_RE.search(heading.get_text(" ", strip=True)):
            self.status = NovelStatus.cancelled
        # The menu pages carry a card per novel: an image whose alt text is the novel's title.
        key = _key(self.novel_title)
        for img in soup.select("img[alt][src]"):
            if _key(str(img["alt"])) == key:
                self.novel_cover = self.absolute_url(str(img["src"]).split("?")[0], page)
                break
        body = soup.select_one("div.entry-content") or soup.select_one("article")
        text = " ".join(body.get_text(" ", strip=True).split()) if body else ""
        author = _AUTHOR.search(text)
        if author:
            self.novel_author = author.group(1).strip()
        summary = _SUMMARY.search(text)
        if summary:
            blurb = summary.group(1).strip()
            tags = _TAGS_END.search(blurb)
            if tags:
                self.novel_tags = [t.strip() for t in tags.group(1).split(",") if t.strip()]
                blurb = blurb[: tags.start()].strip()
            self.novel_synopsis = blurb

    def _download_chapter_body(self, chapter: Chapter) -> str:
        link = self._chapter_link(getattr(self, "_bodies", {}).pop(chapter.url, ""))
        if link is None:
            raise LNException(f"No chapter link for {chapter.url}")
        soup = self.get_soup(link)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {link}")
        tag = soup.select_one("div.post-content")
        if not tag:
            raise LNException(f"No chapter body at {link}")
        # Share/like widgets, and the Previous / Table Of Contents / Next bar (a paragraph of nav links only).
        for junk in tag.select("div.sharedaddy, div#jp-post-flair"):
            junk.decompose()
        for a in tag.select("a[href]"):
            if a.get_text(strip=True) in _NAV_LABELS:
                para = a.closest("p")
                if (
                    para
                    and set(para.get_text(" ", strip=True).replace("|", " ").split()) <= _NAV_WORDS
                ):
                    para.decompose()
        return self.cleaner.extract_contents(tag)
